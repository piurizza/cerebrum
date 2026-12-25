import { type FormEvent, useCallback, useEffect, useId, useRef, useState } from "react";
import {
  createVault,
  errorMessage,
  getInstanceSettings,
  listRemovedVaults,
  listVaults,
  removeVault,
  restoreVault,
} from "../../api/client";
import { useVaults } from "../../context/VaultContext";
import type { InstanceSettings } from "../../types/auth";
import type { CreatedVault, RemovedVault, VaultInfo } from "../../types/vault";
import { ConfirmDialog } from "../ConfirmDialog/ConfirmDialog";
import { type AdminLoad, adminLoadFailure } from "./adminLoad";
import { vaultAccessAnchor } from "./VaultAccessSection";

// How often the list is asked for again while a vault is indexing, as
// `VaultProvider` does (KTD13).
const POLL_MS = 2000;

// The backend's words for a name that belongs to a removed vault (U9).
const RESTORE_HINT = /restore it instead/i;

interface VaultsData {
  settings: InstanceSettings;
  vaults: VaultInfo[];
  removed: RemovedVault[];
}

type Notice =
  | { kind: "created"; name: string; adopted: boolean }
  | { kind: "restored"; name: string; adopted: boolean };

/** The folder a runtime vault lives in: its name inside the base folder. */
function folderOf(settings: InstanceSettings, name: string): string {
  return `${settings.vaults_dir.replace(/\/+$/, "")}/${name}`;
}

function StatusBadge({ vault }: { vault: VaultInfo }) {
  if (vault.status === "indexing") {
    return (
      <span className="tag-pill vault-status vault-status-indexing">
        <span className="vault-spinner" aria-hidden="true" />
        Indexing
      </span>
    );
  }
  if (vault.status === "unavailable") {
    return (
      <span className="tag-pill vault-status vault-status-unavailable">
        Unavailable
      </span>
    );
  }
  return <span className="tag-pill vault-status">Ready</span>;
}

/** Vaults an admin creates, removes and restores without restarting
 * (R14, R15), and every vault's status while its index builds (R16, KTD13).
 * Hidden for a member (403) and while loading; a failed load says so with a
 * retry. Env vaults are listed but can only be changed in the environment. */
export function VaultsSection({ onChanged }: { onChanged?: () => void }) {
  const headingId = useId();
  const nameId = useId();
  const errorId = useId();
  const { refreshVaults } = useVaults();
  const [data, setData] = useState<AdminLoad<VaultsData>>({ status: "loading" });
  const [name, setName] = useState("");
  const [creating, setCreating] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [announcement, setAnnouncement] = useState("");
  const [removing, setRemoving] = useState<string | null>(null);
  const [removeBusy, setRemoveBusy] = useState(false);
  const [removeError, setRemoveError] = useState<string | null>(null);
  const [restoring, setRestoring] = useState<string | null>(null);
  const [restoreError, setRestoreError] = useState<string | null>(null);
  const statuses = useRef(new Map<string, VaultInfo["status"]>());

  /** Says which vaults went from indexing to ready since the last list. */
  const announce = useCallback((vaults: VaultInfo[]) => {
    const ready: string[] = [];
    for (const v of vaults) {
      if (statuses.current.get(v.name) === "indexing" && v.status === "ready") {
        ready.push(v.name);
      }
    }
    statuses.current = new Map(vaults.map((v) => [v.name, v.status]));
    if (ready.length > 0) {
      setAnnouncement(
        ready.length === 1
          ? `Vault ${ready[0]} is ready`
          : `Vaults ${ready.join(", ")} are ready`,
      );
    }
  }, []);

  const load = useCallback(() => {
    Promise.all([getInstanceSettings(), listVaults(true), listRemovedVaults()])
      .then(([settings, vaults, removed]) => {
        announce(vaults);
        setData({ status: "ready", value: { settings, vaults, removed } });
      })
      .catch((err: unknown) => setData(adminLoadFailure(err)));
  }, [announce]);

  useEffect(() => {
    load();
  }, [load]);

  const anyIndexing =
    data.status === "ready" && data.value.vaults.some((v) => v.status === "indexing");
  useEffect(() => {
    if (!anyIndexing) return;
    let cancelled = false;
    const timer = window.setInterval(() => {
      listVaults(true)
        .then((vaults) => {
          if (cancelled) return;
          announce(vaults);
          setData((prev) =>
            prev.status === "ready"
              ? { status: "ready", value: { ...prev.value, vaults } }
              : prev,
          );
        })
        .catch(() => {});
    }, POLL_MS);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [anyIndexing, announce]);

  /** Reloads both lists after a change, and tells the rest of the app. */
  const reloadAfterChange = useCallback(async () => {
    try {
      const [vaults, removed] = await Promise.all([
        listVaults(true),
        listRemovedVaults(),
      ]);
      announce(vaults);
      setData((prev) =>
        prev.status === "ready"
          ? { status: "ready", value: { ...prev.value, vaults, removed } }
          : prev,
      );
    } catch {
      // The next poll or a retry shows what the server has.
    }
    refreshVaults();
    onChanged?.();
  }, [announce, refreshVaults, onChanged]);

  function done(result: CreatedVault, kind: Notice["kind"]) {
    setNotice({ kind, name: result.vault.name, adopted: result.adopted });
  }

  async function submitCreate(event: FormEvent) {
    event.preventDefault();
    const trimmed = name.trim();
    if (!trimmed || creating) return;
    setCreating(true);
    setCreateError(null);
    setNotice(null);
    try {
      const result = await createVault(trimmed);
      setName("");
      done(result, "created");
      await reloadAfterChange();
    } catch (err) {
      setCreateError(errorMessage(err));
    } finally {
      setCreating(false);
    }
  }

  async function restore(vaultName: string) {
    setRestoring(vaultName);
    setRestoreError(null);
    setCreateError(null);
    setNotice(null);
    try {
      const result = await restoreVault(vaultName);
      done(result, "restored");
      await reloadAfterChange();
    } catch (err) {
      setRestoreError(`Could not restore ${vaultName}: ${errorMessage(err)}`);
    } finally {
      setRestoring(null);
    }
  }

  async function confirmRemove() {
    if (removing === null) return;
    setRemoveBusy(true);
    setRemoveError(null);
    try {
      await removeVault(removing);
      setRemoving(null);
      setNotice(null);
      setCreateError(null);
      await reloadAfterChange();
    } catch (err) {
      setRemoveError(errorMessage(err));
    } finally {
      setRemoveBusy(false);
    }
  }

  if (data.status === "hidden" || data.status === "loading") return null;

  if (data.status === "error") {
    return (
      <section className="settings-section" aria-labelledby={headingId}>
        <h2 id={headingId}>Vaults (admin)</h2>
        <div className="settings-load-error">
          <p className="error-text" role="alert">
            Could not load the vaults: {data.message}
          </p>
          <button type="button" className="btn btn-sm" onClick={load}>
            Retry
          </button>
        </div>
      </section>
    );
  }

  const { settings, vaults, removed } = data.value;
  const canCreate = settings.vaults_dir !== "";
  // A removed name the backend says to restore, offered as a button below.
  const typed = name.trim();
  const restoreHint =
    createError !== null &&
    RESTORE_HINT.test(createError) &&
    removed.some((r) => r.name === typed);

  return (
    <section className="settings-section" aria-labelledby={headingId}>
      <h2 id={headingId}>Vaults (admin)</h2>
      <p className="empty-hint">
        Every vault on this server. Vaults set in the environment can only be changed
        there; vaults created here can be removed and restored.
      </p>
      <p className="visually-hidden" role="status">
        {announcement}
      </p>

      <ul className="settings-list">
        {vaults.map((vault) => (
          <li key={vault.name} className="settings-list-item vault-row">
            <div className="settings-list-item-main">
              <span className="settings-list-item-name">{vault.name}</span>
              {vault.is_default && <span className="tag-pill">Main vault</span>}
              <StatusBadge vault={vault} />
            </div>
            <div className="settings-list-item-meta">
              <span>
                {vault.source === "runtime"
                  ? "Created in the app"
                  : "Set in the environment"}
              </span>
              {vault.status === "unavailable" && vault.unavailable_reason && (
                <span className="error-text vault-unavailable-reason">
                  {vault.unavailable_reason}
                </span>
              )}
            </div>
            {vault.source === "runtime" && (
              <button
                type="button"
                className="btn btn-sm"
                aria-label={`Remove ${vault.name}`}
                onClick={() => {
                  setRemoveError(null);
                  setRemoving(vault.name);
                }}
              >
                Remove
              </button>
            )}
          </li>
        ))}
      </ul>

      {removed.length > 0 && (
        <section className="settings-subsection" aria-label="Removed vaults">
          <h3 className="settings-subsection-title">Removed</h3>
          <p className="empty-hint">
            Their folders are still on disk. Restoring one brings back its access rules.
          </p>
          <ul className="settings-list">
            {removed.map((vault) => (
              <li key={vault.name} className="settings-list-item vault-row">
                <div className="settings-list-item-main">
                  <span className="settings-list-item-name">{vault.name}</span>
                </div>
                <div className="settings-list-item-meta">
                  <span>Removed {new Date(vault.removed_at).toLocaleDateString()}</span>
                </div>
                <button
                  type="button"
                  className="btn btn-sm"
                  aria-label={`Restore ${vault.name}`}
                  disabled={restoring !== null}
                  onClick={() => void restore(vault.name)}
                >
                  {restoring === vault.name ? "Restoring..." : "Restore"}
                </button>
              </li>
            ))}
          </ul>
        </section>
      )}
      {restoreError && (
        <p className="error-text" role="alert">
          {restoreError}
        </p>
      )}

      {notice && (
        <p className="vault-notice" role="status">
          {notice.kind === "created"
            ? notice.adopted
              ? `Adopted the existing folder as vault ${notice.name}. `
              : `Created vault ${notice.name} with a new, empty folder. `
            : notice.adopted
              ? `Restored vault ${notice.name} from its existing folder. `
              : `Restored vault ${notice.name} with a new, empty folder. `}
          {notice.kind === "restored"
            ? "Its access rules are back. See "
            : `Only ${settings.admins_use_every_vault ? "admins" : "you"} can use it until you add access in `}
          <a href={`#${vaultAccessAnchor(notice.name)}`}>
            Vault access for {notice.name}
          </a>
          .
        </p>
      )}

      {canCreate ? (
        <>
          {settings.vaults_dir_not_mounted && (
            <p className="error-text" role="alert">
              {settings.vaults_dir} is inside the container, not on a mounted volume, so
              vaults created here will be lost when the container is recreated. Mount a
              volume or host folder at {settings.vaults_dir} in your compose file.
            </p>
          )}
          <form className="settings-inline-form" onSubmit={submitCreate}>
            <div className="rename-field">
              <label htmlFor={nameId}>New vault name</label>
              <input
                id={nameId}
                value={name}
                onChange={(e) => setName(e.target.value)}
                autoComplete="off"
                spellCheck={false}
                aria-invalid={createError !== null}
                aria-describedby={createError ? errorId : undefined}
              />
            </div>
            <button
              type="submit"
              className="btn btn-primary"
              disabled={creating || typed === ""}
            >
              {creating ? "Creating..." : "Create vault"}
            </button>
          </form>
          {createError && (
            <p id={errorId} className="error-text" role="alert">
              {createError}
              {restoreHint && (
                <>
                  {" "}
                  <button
                    type="button"
                    className="btn btn-sm"
                    disabled={restoring !== null}
                    onClick={() => void restore(typed)}
                  >
                    Restore {typed}
                  </button>
                </>
              )}
            </p>
          )}
        </>
      ) : (
        <p className="empty-hint">Set CEREBRUM_VAULTS_DIR to create vaults here.</p>
      )}

      {removing !== null && (
        <ConfirmDialog
          title={`Remove ${removing}`}
          message={`Nobody can open ${removing} while it is removed. Its folder, ${folderOf(settings, removing)}, stays on disk, and you can restore the vault later.`}
          confirmLabel="Remove vault"
          busy={removeBusy}
          error={removeError}
          onConfirm={() => void confirmRemove()}
          onCancel={() => setRemoving(null)}
        />
      )}
    </section>
  );
}
