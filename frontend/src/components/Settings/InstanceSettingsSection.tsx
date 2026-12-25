import {
  type FormEvent,
  type ReactNode,
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
} from "react";
import {
  ApiError,
  errorMessage,
  getInstanceSettings,
  updateInstanceSettings,
} from "../../api/client";
import { useOffline } from "../../context/OfflineContext";
import type { InstanceSettings } from "../../types/auth";
import type { InstanceSettingsUpdate } from "../../types/settings";
import { ConfirmDialog } from "../ConfirmDialog/ConfirmDialog";
import { type AdminLoad, adminLoadFailure } from "./adminLoad";
import { resetAction, SettingRow, SettingRowShell } from "./SettingRow";
import { TimeZonePicker, timeZoneLabel } from "./TimeZonePicker";

const MAIN_VAULT_ACCESS_LABELS: Record<InstanceSettings["main_vault_access"], string> =
  {
    write: "Write",
    read: "Read",
    propose: "Propose",
    none: "No access",
  };

/** Retention as the server stores it: 0 keeps every entry. */
const KEEP_FOREVER = 0;
/** The most days the server accepts: 100 years. */
const MAX_RETENTION_DAYS = 36500;

const logLabel = (on: boolean) => (on ? "On" : "Off");

const retentionLabel = (days: number) =>
  days === KEEP_FOREVER ? "Kept forever" : `${days} days`;

const lifetimeLabel = (days: number) => (days === 0 ? "No limit" : `${days} days`);

/** What the retention controls hold while being edited. */
interface RetentionDraft {
  forever: boolean;
  days: string;
}

/** Edits not yet saved, by field: a field is here only once touched. */
interface Draft {
  activity_log?: boolean;
  activity_retention_days?: RetentionDraft;
  timezone?: string;
  /** Days as typed; empty is no limit. */
  token_max_days?: string;
}

type FieldName = keyof InstanceSettingsUpdate;

function retentionDraftOf(stored: number): RetentionDraft {
  return stored === KEEP_FOREVER
    ? { forever: true, days: "" }
    : { forever: false, days: String(stored) };
}

/** The stored retention a draft means, or `null` when the days are not a
 * whole number from 1 to `MAX_RETENTION_DAYS`. */
function retentionOf(draft: RetentionDraft): number | null {
  if (draft.forever) return KEEP_FOREVER;
  const days = draft.days.trim();
  if (!/^\d+$/.test(days)) return null;
  const count = Number(days);
  return count >= 1 && count <= MAX_RETENTION_DAYS ? count : null;
}

/** Whether keeping entries for `next` days deletes some a retention of
 * `current` keeps (0 is forever). */
function shortens(current: number, next: number): boolean {
  if (next === KEEP_FOREVER) return false;
  return current === KEEP_FOREVER || next < current;
}

interface Planned {
  change: InstanceSettingsUpdate;
  /** Why the edits cannot be saved yet. */
  invalid: string | null;
  /** What the change deletes or stops: asked about before saving. */
  warnings: string[];
  titles: string[];
  /** What to say once saved, when not "Saved.". */
  done?: string;
}

const LOG_OFF = {
  titles: ["Switch the activity log off"],
  warnings: [
    "Cerebrum stops recording note and other activity. Changes to these settings and to vault preferences are still recorded.",
  ],
};

/** What saving `draft` sends: the fields whose edit differs from what
 * applies now, never one a variable locks. */
function plan(draft: Draft, settings: InstanceSettings): Planned {
  const { fields } = settings;
  const planned: Planned = { change: {}, invalid: null, warnings: [], titles: [] };

  const log = draft.activity_log;
  if (
    log !== undefined &&
    !fields.activity_log.locked &&
    log !== fields.activity_log.value
  ) {
    planned.change.activity_log = log;
    if (!log) {
      planned.titles.push(...LOG_OFF.titles);
      planned.warnings.push(...LOG_OFF.warnings);
    }
  }

  const retention = draft.activity_retention_days;
  if (retention !== undefined && !fields.activity_retention_days.locked) {
    const days = retentionOf(retention);
    const current = fields.activity_retention_days.value;
    if (days === null) {
      planned.invalid = `Enter a whole number of days from 1 to ${MAX_RETENTION_DAYS}, or keep entries forever.`;
    } else if (days !== current) {
      planned.change.activity_retention_days = days;
      if (shortens(current, days)) {
        planned.titles.push("Shorten activity retention");
        planned.warnings.push(
          `Entries older than ${days} days are deleted at the next prune. They can't be recovered.`,
        );
      }
    }
  }

  const lifetime = draft.token_max_days;
  if (lifetime !== undefined && !fields.token_max_days.locked) {
    const days = lifetime.trim() === "" ? 0 : Number(lifetime);
    if (!/^\s*\d*\s*$/.test(lifetime) || days > MAX_RETENTION_DAYS) {
      planned.invalid = `Enter a whole number of days up to ${MAX_RETENTION_DAYS} for the token lifetime, or leave it empty.`;
    } else if (days !== fields.token_max_days.value) {
      planned.change.token_max_days = days;
    }
  }

  const zone = draft.timezone;
  if (zone !== undefined && !fields.timezone.locked && zone !== fields.timezone.value) {
    planned.change.timezone = zone;
  }
  return planned;
}

/** The instance-wide switches (R1, R3): the ones an admin can change here
 * (the activity log, how long it is kept, the time zone) in one form, and
 * what only the server's environment sets, read-only. A field a variable
 * sets is locked: it shows its value and the variable, and the value saved
 * in the app under it, which applies if the variable is removed. Hidden for
 * a member (403) and while loading; a failed load says so with a retry.
 * `onSaved` runs after each saved change. */
export function InstanceSettingsSection({ onSaved }: { onSaved?: () => void }) {
  const headingId = useId();
  const [settings, setSettings] = useState<AdminLoad<InstanceSettings>>({
    status: "loading",
  });

  // The newest request's number: an answer to an older one (a slow reload
  // that a save has overtaken) is dropped, so it can't show stale data.
  const latest = useRef(0);

  const load = useCallback(() => {
    const request = ++latest.current;
    getInstanceSettings()
      .then((value) => {
        if (request === latest.current) setSettings({ status: "ready", value });
      })
      .catch((err: unknown) => {
        if (request !== latest.current) return;
        setSettings((current) =>
          current.status === "ready" ? current : adminLoadFailure(err),
        );
      });
  }, []);

  /** A save's answer is newer than any load still in flight. */
  const saved = useCallback(
    (value: InstanceSettings) => {
      latest.current += 1;
      setSettings({ status: "ready", value });
      onSaved?.();
    },
    [onSaved],
  );

  useEffect(() => {
    load();
  }, [load]);

  if (settings.status === "hidden" || settings.status === "loading") return null;

  let body: ReactNode;
  if (settings.status === "error") {
    body = (
      <div className="settings-load-error">
        <p className="error-text" role="alert">
          Could not load the instance settings: {settings.message}
        </p>
        <button type="button" className="btn btn-sm" onClick={load}>
          Retry
        </button>
      </div>
    );
  } else {
    body = (
      <InstanceSettingsBody settings={settings.value} onSaved={saved} onStale={load} />
    );
  }

  return (
    <section className="settings-section" aria-labelledby={headingId}>
      <h2 id={headingId}>Instance settings (admin)</h2>
      <p className="empty-hint">
        Changes made here are saved in Cerebrum. A setting that is also set in the
        server's environment wins: it is read-only here, and its variable has to be
        removed before it can be changed.
      </p>
      {body}
    </section>
  );
}

function InstanceSettingsBody({
  settings,
  onSaved,
  onStale,
}: {
  settings: InstanceSettings;
  onSaved: (settings: InstanceSettings) => void;
  /** The server says this page is out of date: load it again. */
  onStale: () => void;
}) {
  const { isOffline } = useOffline();
  const editableId = useId();
  const environmentId = useId();
  const [draft, setDraft] = useState<Draft>({});
  const [saving, setSaving] = useState(false);
  // Set at once, where `saving` only changes after a render: a second submit
  // before then must not send the change twice.
  const sending = useRef(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [confirming, setConfirming] = useState<Planned | null>(null);
  const { fields } = settings;

  const planned = plan(draft, settings);
  const dirty = Object.keys(planned.change).length > 0 || planned.invalid !== null;
  const editable = [
    fields.activity_log,
    fields.activity_retention_days,
    fields.timezone,
    fields.token_max_days,
  ].some((field) => !field.locked);

  function edit(change: Draft) {
    setNotice(null);
    setDraft((current) => ({ ...current, ...change }));
  }

  /** Sends `change`, then shows what the server says now. A 409 means a
   * variable locked a field since this page loaded: say so and load it
   * again. */
  async function send(
    change: InstanceSettingsUpdate,
    done: string,
    settled: FieldName[],
  ) {
    if (sending.current) return;
    sending.current = true;
    setSaving(true);
    setError(null);
    setNotice(null);
    try {
      const next = await updateInstanceSettings(change);
      onSaved(next);
      setDraft((current) => {
        const rest = { ...current };
        for (const name of settled) delete rest[name];
        return rest;
      });
      setNotice(done);
    } catch (err) {
      setError(errorMessage(err));
      // A variable locked a field since this page loaded: show the page as
      // the server has it now. Edits to a locked field are no longer sent.
      if (err instanceof ApiError && err.status === 409) onStale();
    } finally {
      sending.current = false;
      setSaving(false);
    }
  }

  const settledBy = (change: InstanceSettingsUpdate) =>
    Object.keys(change) as FieldName[];

  function handleSubmit(event: FormEvent) {
    event.preventDefault();
    if (!dirty || saving) return;
    if (planned.invalid) {
      setNotice(null);
      setError(planned.invalid);
      return;
    }
    if (planned.warnings.length > 0) {
      setConfirming(planned);
      return;
    }
    void send(planned.change, "Saved.", settledBy(planned.change));
  }

  function resetField(field: FieldName, done: string) {
    const { locked, value, fallback_value } = fields.activity_log;
    if (field === "activity_log" && !locked && value && !fallback_value) {
      setConfirming({
        change: { activity_log: null },
        invalid: null,
        ...LOG_OFF,
        done,
      });
      return;
    }
    void send({ [field]: null }, done, [field]);
  }

  const log = draft.activity_log ?? fields.activity_log.value;
  const retention =
    draft.activity_retention_days ??
    retentionDraftOf(fields.activity_retention_days.value);
  const zone = draft.timezone ?? fields.timezone.value;
  const retentionDays = retentionOf(retention);
  const lifetime =
    draft.token_max_days ??
    (fields.token_max_days.value === 0 ? "" : String(fields.token_max_days.value));

  return (
    <>
      <section className="settings-subsection" aria-labelledby={editableId}>
        <h3 id={editableId} className="settings-subsection-title">
          Editable here
        </h3>
        {editable ? (
          <form onSubmit={handleSubmit} className="settings-section" noValidate>
            <ul className="settings-list">
              {!fields.activity_log.locked && (
                <SettingRow
                  label="Activity log"
                  field={fields.activity_log}
                  display={logLabel}
                  help="Records note and other activity. Changes to these settings are always recorded."
                  disabled={saving || isOffline}
                  onReset={() =>
                    resetField("activity_log", `${resetAction(fields.activity_log)}.`)
                  }
                  control={(aria) => (
                    <label className="settings-checkbox settings-row-field">
                      <input
                        type="checkbox"
                        {...aria}
                        checked={log}
                        disabled={saving}
                        onChange={(event) =>
                          edit({ activity_log: event.target.checked })
                        }
                      />
                      Record activity
                    </label>
                  )}
                />
              )}
              {!fields.activity_retention_days.locked && (
                <SettingRow
                  label="Activity log retention"
                  field={fields.activity_retention_days}
                  display={retentionLabel}
                  help={
                    retention.forever
                      ? "Entries are kept forever."
                      : retentionDays === null
                        ? "Entries older than this many days are deleted at the next prune."
                        : `Entries older than ${retentionDays} days are deleted at the next prune.`
                  }
                  disabled={saving || isOffline}
                  onReset={() =>
                    resetField(
                      "activity_retention_days",
                      `${resetAction(fields.activity_retention_days)}.`,
                    )
                  }
                  control={(aria) => (
                    <span className="settings-row-field">
                      <input
                        type="number"
                        min={1}
                        max={MAX_RETENTION_DAYS}
                        step={1}
                        inputMode="numeric"
                        {...aria}
                        value={retention.days}
                        disabled={saving || retention.forever}
                        onChange={(event) =>
                          edit({
                            activity_retention_days: {
                              forever: false,
                              days: event.target.value,
                            },
                          })
                        }
                      />
                      <span aria-hidden="true">days</span>
                      <label className="settings-checkbox">
                        <input
                          type="checkbox"
                          checked={retention.forever}
                          disabled={saving}
                          onChange={(event) =>
                            edit({
                              activity_retention_days: {
                                forever: event.target.checked,
                                days: retention.days,
                              },
                            })
                          }
                        />
                        Keep forever
                      </label>
                    </span>
                  )}
                />
              )}
              {!fields.timezone.locked && (
                <SettingRow
                  label="Time zone"
                  field={fields.timezone}
                  display={(value) => timeZoneLabel(value, settings.server_timezone)}
                  resetDisplay={(value) => timeZoneLabel(value)}
                  help="Sets what day it is for agents asking for today's tasks and for the review lists."
                  disabled={saving || isOffline}
                  onReset={() =>
                    resetField("timezone", `${resetAction(fields.timezone)}.`)
                  }
                  control={(aria) => (
                    <TimeZonePicker
                      value={zone}
                      serverZone={settings.server_timezone}
                      aria={aria}
                      disabled={saving}
                      onChange={(value) => edit({ timezone: value })}
                    />
                  )}
                />
              )}
              {!fields.token_max_days.locked && (
                <SettingRow
                  label="Longest token lifetime"
                  field={fields.token_max_days}
                  display={lifetimeLabel}
                  help="New API tokens must end within this many days. Tokens made before keep working as they were."
                  disabled={saving || isOffline}
                  onReset={() =>
                    resetField(
                      "token_max_days",
                      `${resetAction(fields.token_max_days)}.`,
                    )
                  }
                  control={(aria) => (
                    <span className="settings-row-field">
                      <input
                        // Not a number field: one gives "" for a mistyped "9e",
                        // and empty means no limit here.
                        type="text"
                        inputMode="numeric"
                        placeholder="none"
                        {...aria}
                        value={lifetime}
                        disabled={saving}
                        onChange={(event) =>
                          edit({ token_max_days: event.target.value })
                        }
                      />
                      <span aria-hidden="true">days</span>
                    </span>
                  )}
                />
              )}
            </ul>
            <div className="settings-inline-form">
              <button
                type="submit"
                className="btn btn-primary"
                disabled={saving || isOffline || !dirty}
              >
                {saving ? "Saving..." : "Save"}
              </button>
            </div>
            {isOffline && (
              <p className="empty-hint">
                Reconnect to the server to change these settings.
              </p>
            )}
            {error && (
              <p className="error-text" role="alert">
                {error}
              </p>
            )}
            {notice && <p role="status">{notice}</p>}
          </form>
        ) : (
          <p className="empty-hint">
            The server's environment sets all of these, so none can be changed here.
          </p>
        )}
      </section>

      <section className="settings-subsection" aria-labelledby={environmentId}>
        <h3 id={environmentId} className="settings-subsection-title">
          Set in the environment (read-only)
        </h3>
        <ul className="settings-list">
          {fields.activity_log.locked && (
            <SettingRow
              label="Activity log"
              field={fields.activity_log}
              display={logLabel}
              disabled={saving || isOffline}
              onReset={() => resetField("activity_log", "Cleared the saved value.")}
              control={() => null}
            />
          )}
          {fields.activity_retention_days.locked && (
            <SettingRow
              label="Activity log retention"
              field={fields.activity_retention_days}
              display={retentionLabel}
              disabled={saving || isOffline}
              onReset={() =>
                resetField("activity_retention_days", "Cleared the saved value.")
              }
              control={() => null}
            />
          )}
          {fields.timezone.locked && (
            <SettingRow
              label="Time zone"
              field={fields.timezone}
              display={(value) => timeZoneLabel(value, settings.server_timezone)}
              resetDisplay={(value) => timeZoneLabel(value)}
              disabled={saving || isOffline}
              onReset={() => resetField("timezone", "Cleared the saved value.")}
              control={() => null}
            />
          )}
          {fields.token_max_days.locked && (
            <SettingRow
              label="Longest token lifetime"
              field={fields.token_max_days}
              display={lifetimeLabel}
              disabled={saving || isOffline}
              onReset={() => resetField("token_max_days", "Cleared the saved value.")}
              control={() => null}
            />
          )}
          <SettingRowShell
            label="Main vault access without a rule"
            value={MAIN_VAULT_ACCESS_LABELS[settings.main_vault_access]}
            note={
              settings.main_vault_access_env_var ? (
                <span>
                  Set on the server by <code>{settings.main_vault_access_env_var}</code>
                  .
                </span>
              ) : (
                <span>Change it in the Access tab.</span>
              )
            }
          />
          <SettingRowShell
            label="Folder for vaults created in the app"
            value={settings.vaults_dir || "Not set"}
            note={<code>CEREBRUM_VAULTS_DIR</code>}
          />
        </ul>
      </section>

      {confirming && (
        <ConfirmDialog
          title={confirming.titles.join(" and ")}
          message={confirming.warnings.join(" ")}
          confirmLabel="Save"
          onConfirm={() => {
            const { change, done = "Saved." } = confirming;
            setConfirming(null);
            void send(change, done, settledBy(change));
          }}
          onCancel={() => setConfirming(null)}
        />
      )}
    </>
  );
}
