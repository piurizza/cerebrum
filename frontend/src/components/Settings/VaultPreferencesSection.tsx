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
  getVaultPreferences,
  updateVaultPreferences,
} from "../../api/client";
import { useOffline } from "../../context/OfflineContext";
import { vaultRefOf } from "../../lib/vaultRef";
import { type LinkFormat, loadVaultSettings } from "../../lib/vaultSettings";
import type {
  StringSetting,
  VaultPreferences,
  VaultPreferencesUpdate,
} from "../../types/settings";
import type { VaultInfo } from "../../types/vault";
import { type AdminLoad, orNullWhenMissing } from "./adminLoad";
import { resetAction, SettingRow } from "./SettingRow";

type FieldName = keyof VaultPreferencesUpdate;

/** Edits not yet saved, by field: a field is here only once touched. */
interface Draft {
  daily_note_folder?: string;
  templates_folder?: string;
  link_format?: LinkFormat;
  home_note?: string;
  daily_heading?: string;
}

const LINK_FORMAT_LABELS: Record<LinkFormat, string> = {
  markdown: "Markdown links",
  wikilink: "Wikilinks",
};

/** What an empty field says, and what its reset button calls it. */
const EMPTY_LABELS: Partial<Record<FieldName, { value: string; reset: string }>> = {
  home_note: { value: "None: opens on the tag browser", reset: "None" },
  daily_heading: { value: "The full date", reset: "The full date" },
};

interface PreferencesData {
  preferences: Record<string, VaultPreferences>;
  /** The vaults the server answers 404 on (one that failed to start): shown
   * as not served, with nothing to change. */
  missing: Set<string>;
}

/** A 403 hides the section; any other failure (a vault that cannot be
 * reached included) is shown with a retry. */
function loadFailure(err: unknown): AdminLoad<PreferencesData> {
  if (err instanceof ApiError && err.status === 403) return { status: "hidden" };
  return { status: "error", message: errorMessage(err) };
}

/** How each vault's notes behave (R2): its daily-note folder, templates
 * folder, link format and home note, one block per vault the viewer
 * maintains, owns or (as an admin) every vault, the main vault first. A
 * field a server variable sets is shown read-only with the variable's name
 * (R3, R4); one a vault inherits from the main vault's server setting says
 * so. Saving refreshes what the editor knows about the vault, so the new
 * folders apply without a reload. The parent decides who sees this. */
export function VaultPreferencesSection({ vaults }: { vaults: VaultInfo[] }) {
  const headingId = useId();
  const [data, setData] = useState<AdminLoad<PreferencesData>>({ status: "loading" });
  // Why the last reload failed, shown above the preferences already loaded.
  const [reloadError, setReloadError] = useState<string | null>(null);
  const names = [...vaults]
    .sort((a, b) => Number(b.is_default) - Number(a.is_default))
    .map((v) => v.name)
    .join("\n");

  // One tick for each load and each save, so a load's answer can tell which
  // saves happened after it was asked for.
  const clock = useRef(0);
  // The newest load: an answer to an older one is dropped.
  const newestLoad = useRef(0);
  // When each vault was last saved.
  const savedAt = useRef<Record<string, number>>({});

  const load = useCallback(() => {
    const listed = names.split("\n");
    const request = ++clock.current;
    newestLoad.current = request;
    setData((current) =>
      current.status === "ready" ? current : { status: "loading" },
    );
    // Per vault, so one that failed to start (404) does not take the
    // others' preferences down with it.
    Promise.all(listed.map((name) => orNullWhenMissing(getVaultPreferences(name))))
      .then((answers) => {
        if (request !== newestLoad.current) return;
        const preferences: Record<string, VaultPreferences> = {};
        const missing = new Set<string>();
        listed.forEach((name, i) => {
          const answer = answers[i];
          if (answer === null) missing.add(name);
          else preferences[name] = answer;
        });
        setData((current) => {
          // A vault saved since this load began has newer data than the
          // answer: keep what the save showed.
          if (current.status === "ready") {
            for (const name of listed) {
              const kept = current.value.preferences[name];
              if ((savedAt.current[name] ?? 0) > request && kept !== undefined) {
                preferences[name] = kept;
                missing.delete(name);
              }
            }
          }
          return { status: "ready", value: { preferences, missing } };
        });
        setReloadError(null);
      })
      .catch((err: unknown) => {
        if (request !== newestLoad.current) return;
        setData((current) => (current.status === "ready" ? current : loadFailure(err)));
        setReloadError(errorMessage(err));
      });
  }, [names]);

  useEffect(() => {
    load();
  }, [load]);

  function saved(vault: string, next: VaultPreferences) {
    savedAt.current[vault] = ++clock.current;
    setData((current) =>
      current.status === "ready"
        ? {
            ...current,
            value: {
              ...current.value,
              preferences: { ...current.value.preferences, [vault]: next },
            },
          }
        : current,
    );
  }

  if (data.status === "hidden") return null;

  let body: ReactNode;
  if (data.status === "loading") {
    body = <p className="loading-indicator">Loading...</p>;
  } else if (data.status === "error") {
    body = (
      <div className="settings-load-error">
        <p className="error-text" role="alert">
          Could not load vault preferences: {data.message}
        </p>
        <button type="button" className="btn btn-sm" onClick={load}>
          Retry
        </button>
      </div>
    );
  } else {
    const { preferences, missing } = data.value;
    const panels = [...vaults]
      .sort((a, b) => Number(b.is_default) - Number(a.is_default))
      .map((vault) => (
        <VaultPreferencesPanel
          key={vault.name}
          vault={vault}
          preferences={preferences[vault.name] ?? null}
          served={missing.has(vault.name) ? "no" : "unknown"}
          onSaved={(next) => saved(vault.name, next)}
          onStale={load}
        />
      ));
    body = (
      <>
        {reloadError !== null && (
          <div className="settings-load-error">
            <p className="error-text" role="alert">
              Could not load vault preferences again: {reloadError}
            </p>
            <button type="button" className="btn btn-sm" onClick={load}>
              Retry
            </button>
          </div>
        )}
        {panels}
      </>
    );
  }

  return (
    <section className="settings-section" aria-labelledby={headingId}>
      <h2 id={headingId}>Vault preferences</h2>
      <p className="empty-hint">
        You maintain {vaults.length === 1 ? "this vault" : "these vaults"}, so you set
        how {vaults.length === 1 ? "its" : "their"} notes work: where daily notes and
        templates go, how links are written and which note opens first. A setting the
        server's environment sets is read-only here.
      </p>
      {body}
    </section>
  );
}

function VaultPreferencesPanel({
  vault,
  preferences,
  served,
  onSaved,
  onStale,
}: {
  vault: VaultInfo;
  /** `null` until the vault's answer is in, or while it is not served. */
  preferences: VaultPreferences | null;
  /** `no`: the server answered 404. Otherwise whatever `preferences` is
   * decides: a vault with no answer yet is still loading. */
  served: "no" | "unknown";
  onSaved: (preferences: VaultPreferences) => void;
  onStale: () => void;
}) {
  const { isOffline } = useOffline();
  const headingId = useId();
  const [draft, setDraft] = useState<Draft>({});
  const [saving, setSaving] = useState(false);
  // Set at once, where `saving` only changes after a render: a second submit
  // before then must not send the change twice.
  const sending = useRef(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const title = (
    <h3 id={headingId} className="settings-subsection-title">
      {vault.name}
      {vault.is_default && <span className="tag-pill">Main vault</span>}
    </h3>
  );

  if (served === "no") {
    return (
      <section className="settings-subsection" aria-labelledby={headingId}>
        {title}
        <p className="empty-hint">
          This vault isn't served right now, so its preferences can't be changed.
        </p>
      </section>
    );
  }
  if (preferences === null) {
    return (
      <section className="settings-subsection" aria-labelledby={headingId}>
        {title}
        <p className="loading-indicator">Loading...</p>
      </section>
    );
  }

  const prefs = preferences;
  const names: FieldName[] = [
    "daily_note_folder",
    "templates_folder",
    "link_format",
    "home_note",
    "daily_heading",
  ];
  // An older server doesn't have this one.
  if (!prefs.daily_heading) names.pop();

  // What saving sends: the fields whose edit differs from what applies now,
  // never one a variable locks.
  const change: VaultPreferencesUpdate = {};
  for (const name of names) {
    const edit = draft[name];
    if (edit === undefined || prefs[name].locked) continue;
    const next =
      typeof edit === "string" && name !== "link_format" ? edit.trim() : edit;
    if (next !== prefs[name].value) Object.assign(change, { [name]: next });
  }
  const dirty = Object.keys(change).length > 0;
  const editable = names.some((name) => !prefs[name].locked);

  const value = <K extends keyof Draft>(name: K) =>
    (draft[name] ?? prefs[name].value) as NonNullable<Draft[K]>;

  function edit(next: Draft) {
    setNotice(null);
    setDraft((current) => ({ ...current, ...next }));
  }

  /** Sends `body`, then shows what the server says now. A 409 means a
   * variable locked a field since this page loaded: say so and load it
   * again. */
  async function send(body: VaultPreferencesUpdate, done: string) {
    if (sending.current) return;
    sending.current = true;
    setSaving(true);
    setError(null);
    setNotice(null);
    try {
      const next = await updateVaultPreferences(vault.name, body);
      onSaved(next);
      setDraft((current) => {
        const rest = { ...current };
        for (const name of Object.keys(body) as FieldName[]) delete rest[name];
        return rest;
      });
      setNotice(done);
      // The editor creates daily notes and templates from what it last read.
      void loadVaultSettings(vaultRefOf(vault));
    } catch (err) {
      setError(errorMessage(err));
      if (err instanceof ApiError && err.status === 409) onStale();
    } finally {
      sending.current = false;
      setSaving(false);
    }
  }

  function handleSubmit(event: FormEvent) {
    event.preventDefault();
    if (dirty && !saving) void send(change, "Saved.");
  }

  const rowProps = (name: FieldName) => ({
    disabled: saving || isOffline,
    onReset: () =>
      void send(
        { [name]: null },
        prefs[name].locked
          ? "Cleared the saved value."
          : `${resetAction(prefs[name])}.`,
      ),
  });

  const textRow = (
    name: "daily_note_folder" | "templates_folder" | "home_note" | "daily_heading",
    label: string,
    help: string,
    placeholder?: string,
  ) => (
    <SettingRow<string>
      label={label}
      field={prefs[name] as StringSetting}
      display={(v) => v || (EMPTY_LABELS[name]?.value ?? v)}
      resetDisplay={(v) => v || (EMPTY_LABELS[name]?.reset ?? v)}
      help={help}
      {...rowProps(name)}
      control={(aria) => (
        <span className="settings-row-field">
          <input
            type="text"
            {...aria}
            value={value(name)}
            placeholder={placeholder}
            autoCapitalize="none"
            autoCorrect="off"
            spellCheck={false}
            disabled={saving}
            onChange={(event) => edit({ [name]: event.target.value })}
          />
        </span>
      )}
    />
  );

  return (
    <section className="settings-subsection" aria-labelledby={headingId}>
      {title}
      <form onSubmit={handleSubmit} className="settings-section">
        <ul className="settings-list">
          {textRow(
            "daily_note_folder",
            "Daily note folder",
            "Where Today creates daily notes, inside the vault.",
          )}
          {names.includes("daily_heading") &&
            textRow(
              "daily_heading",
              "Daily note heading",
              "How a new daily note writes its date, such as YYYY-MM-DD or dddd, D MMMM YYYY.",
              "The full date",
            )}
          {textRow(
            "templates_folder",
            "Templates folder",
            "Notes in this folder can be used as templates.",
          )}
          <SettingRow
            label="Link format"
            field={prefs.link_format}
            display={(v) => LINK_FORMAT_LABELS[v]}
            help="How the editor writes links to other notes."
            {...rowProps("link_format")}
            control={(aria) => (
              <span className="settings-row-field">
                <select
                  {...aria}
                  value={value("link_format")}
                  disabled={saving}
                  onChange={(event) =>
                    edit({ link_format: event.target.value as LinkFormat })
                  }
                >
                  {(Object.keys(LINK_FORMAT_LABELS) as LinkFormat[]).map((format) => (
                    <option key={format} value={format}>
                      {LINK_FORMAT_LABELS[format]}
                    </option>
                  ))}
                </select>
              </span>
            )}
          />
          {textRow(
            "home_note",
            "Home note",
            "The note this vault opens on, such as index.md. Leave it empty to open on the tag browser.",
            "Tag browser",
          )}
        </ul>
        {editable && (
          <div className="settings-inline-form">
            <button
              type="submit"
              className="btn btn-primary"
              aria-label={saving ? undefined : `Save preferences of ${vault.name}`}
              disabled={saving || isOffline || !dirty}
            >
              {saving ? "Saving..." : "Save"}
            </button>
          </div>
        )}
        {isOffline && (
          <p className="empty-hint">Reconnect to the server to change preferences.</p>
        )}
        {error && (
          <p className="error-text" role="alert">
            {error}
          </p>
        )}
        {notice && <p role="status">{notice}</p>}
      </form>
    </section>
  );
}
