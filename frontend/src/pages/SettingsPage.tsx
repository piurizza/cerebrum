import {
  type FormEvent,
  type ReactNode,
  useCallback,
  useEffect,
  useId,
  useState,
  useSyncExternalStore,
} from "react";
import { useLocation, useNavigate } from "react-router-dom";
import {
  changePassword,
  createApiToken,
  createInvite,
  deactivateAccount,
  errorMessage,
  getLinkedIdentity,
  listAccounts,
  listApiTokens,
  listVaults,
  revokeApiToken,
  startOidc,
  unlinkIdentity,
} from "../api/client";
import { ConfirmDialog } from "../components/ConfirmDialog/ConfirmDialog";
import { ActivitySection } from "../components/Settings/ActivitySection";
import { AgentsSection } from "../components/Settings/AgentsSection";
import { AppearanceSection } from "../components/Settings/AppearanceSection";
import { type AdminLoad, adminLoadFailure } from "../components/Settings/adminLoad";
import { InstanceSettingsSection } from "../components/Settings/InstanceSettingsSection";
import { NoteProblemsSection } from "../components/Settings/NoteProblemsSection";
import { OneTimeSecret } from "../components/Settings/OneTimeSecret";
import { OwnedVaultAccessSection } from "../components/Settings/OwnedVaultAccessSection";
import { PropertiesSection } from "../components/Settings/PropertiesSection";
import { SettingsTabList, SettingsTabPanel } from "../components/Settings/SettingsTabs";
import {
  limitsOf,
  NO_LIMITS,
  TokenLimitFields,
} from "../components/Settings/TokenLimitFields";
import { AccountTokens, TokenList } from "../components/Settings/TokenList";
import { TrashSection } from "../components/Settings/TrashSection";
import { VaultAccessSection } from "../components/Settings/VaultAccessSection";
import { VaultPreferencesSection } from "../components/Settings/VaultPreferencesSection";
import { VaultsSection } from "../components/Settings/VaultsSection";
import { useAuth } from "../context/AuthContext";
import { useOffline } from "../context/OfflineContext";
import { useVaults } from "../context/VaultContext";
import { useAuthMethods, useOneShotSearchParams } from "../hooks/useAuthMethods";
import { atLeast } from "../lib/accessLadder";
import { formatTimestamp } from "../lib/formatDate";
import { oidcErrorMessage } from "../lib/oidcErrors";
import {
  canInstall,
  isStandalone,
  promptInstall,
  subscribeInstall,
} from "../lib/pwaInstall";
import { redirectTo } from "../lib/redirect";
import type { AccountSummary, ApiTokenMeta, LinkedIdentity } from "../types/auth";
import type { VaultInfo } from "../types/vault";

// Mirrors the backend's floor (accounts/service.py's _MIN_PASSWORD_LENGTH)
// so the obvious mistake is caught before a round trip; the server still
// enforces it either way.
const MIN_PASSWORD_LENGTH = 12;

/** Change the signed-in account's password. The server signs out every
 * other session as part of the change, so this is also how to recover from
 * a leaked password. Exported for a focused test that doesn't need the
 * whole page's API mocks. */
export function ChangePasswordSection() {
  const { isOffline } = useOffline();
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    setDone(false);
    if (newPassword.length < MIN_PASSWORD_LENGTH) {
      setError(`New password must be at least ${MIN_PASSWORD_LENGTH} characters.`);
      return;
    }
    if (newPassword !== confirmPassword) {
      setError("New passwords don't match.");
      return;
    }
    setSaving(true);
    setError(null);
    try {
      await changePassword(currentPassword, newPassword);
      setCurrentPassword("");
      setNewPassword("");
      setConfirmPassword("");
      setDone(true);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setSaving(false);
    }
  }

  return (
    <section className="settings-section">
      <h2>Change password</h2>
      <form onSubmit={handleSubmit} className="settings-stacked-form">
        <label className="rename-field">
          Current password
          <input
            type="password"
            autoComplete="current-password"
            value={currentPassword}
            onChange={(event) => setCurrentPassword(event.target.value)}
          />
        </label>
        <label className="rename-field">
          New password
          <input
            type="password"
            autoComplete="new-password"
            value={newPassword}
            onChange={(event) => setNewPassword(event.target.value)}
          />
        </label>
        <label className="rename-field">
          Confirm new password
          <input
            type="password"
            autoComplete="new-password"
            value={confirmPassword}
            onChange={(event) => setConfirmPassword(event.target.value)}
          />
        </label>
        <button
          type="submit"
          className="btn btn-primary"
          disabled={
            saving || isOffline || !currentPassword || !newPassword || !confirmPassword
          }
        >
          {saving ? "Saving..." : "Change password"}
        </button>
      </form>
      {isOffline && (
        <p className="empty-hint">Reconnect to the server to change your password.</p>
      )}
      {error && (
        <p className="error-text" role="alert">
          {error}
        </p>
      )}
      {done && (
        <p role="status">Password changed. Every other device has been signed out.</p>
      )}
    </section>
  );
}

type IdentityState = LinkedIdentity | "loading" | "error";

/** Link this account to the configured sign-in provider, or unlink it
 * (R8, R9). Linking is a round trip through the provider: `startOidc`
 * returns the provider's URL and the callback brings the browser back to
 * `/settings`, with `?oidc_error=<code>` when it failed. */
function SignInProviderSection({
  providerName,
  identity,
  initialError,
  onChanged,
}: {
  providerName: string;
  identity: IdentityState;
  initialError: string | null;
  onChanged: () => void;
}) {
  const { isOffline } = useOffline();
  const headingId = useId();
  const unlinkHintId = useId();
  const [currentPassword, setCurrentPassword] = useState("");
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<string | null>(initialError);
  const [confirmingUnlink, setConfirmingUnlink] = useState(false);
  const [unlinking, setUnlinking] = useState(false);
  const [unlinkError, setUnlinkError] = useState<string | null>(null);

  async function handleLink(event: FormEvent) {
    event.preventDefault();
    if (typeof identity !== "object") return;
    setError(null);
    setStarting(true);
    try {
      // An account with a password must re-enter it (KTD5), so a stolen
      // short-lived access token can't add a lasting way in.
      const { authorization_url } = await startOidc(
        identity.has_password
          ? { intent: "link", current_password: currentPassword }
          : { intent: "link" },
      );
      redirectTo(authorization_url);
    } catch (err) {
      setError(errorMessage(err));
      setStarting(false);
    }
  }

  async function handleUnlink() {
    setUnlinking(true);
    setUnlinkError(null);
    try {
      await unlinkIdentity();
      setConfirmingUnlink(false);
      onChanged();
    } catch (err) {
      setUnlinkError(errorMessage(err));
    } finally {
      setUnlinking(false);
    }
  }

  let body: ReactNode;
  if (identity === "loading") {
    body = <p className="loading-indicator">Loading...</p>;
  } else if (identity === "error") {
    body = (
      <p className="error-text" role="alert">
        Could not load your sign-in provider link.
      </p>
    );
  } else if (identity.linked) {
    body = (
      <>
        <p>
          Linked to {providerName} as{" "}
          <strong>{identity.display_name ?? "an account with no name"}</strong>.
        </p>
        {identity.group_access_ends !== null && (
          <p className="empty-hint">
            Your groups at {providerName} give you vaults until{" "}
            {formatTimestamp(identity.group_access_ends)}. Signing in with{" "}
            {providerName} again renews it.
          </p>
        )}
        <div>
          <button
            type="button"
            className="btn btn-danger-outline"
            disabled={isOffline || !identity.password_usable}
            aria-describedby={identity.password_usable ? undefined : unlinkHintId}
            onClick={() => {
              setUnlinkError(null);
              setConfirmingUnlink(true);
            }}
          >
            Unlink
          </button>
        </div>
        {!identity.password_usable && (
          <p id={unlinkHintId} className="empty-hint">
            Your account has no password that signs you in, so unlinking {providerName}{" "}
            would lock you out.
          </p>
        )}
      </>
    );
  } else {
    body = (
      <>
        <p className="empty-hint">
          Link your {providerName} account to sign in to Cerebrum with it.
        </p>
        <form onSubmit={handleLink} className="settings-stacked-form">
          {identity.has_password && (
            <label className="rename-field">
              Current password
              <input
                type="password"
                autoComplete="current-password"
                value={currentPassword}
                onChange={(event) => setCurrentPassword(event.target.value)}
              />
            </label>
          )}
          <button
            type="submit"
            className="btn btn-primary"
            disabled={
              starting || isOffline || (identity.has_password && !currentPassword)
            }
          >
            Link {providerName} account
          </button>
        </form>
      </>
    );
  }

  return (
    <section className="settings-section" aria-labelledby={headingId}>
      <h2 id={headingId}>Sign-in provider</h2>
      {body}
      {isOffline && typeof identity === "object" && (
        <p className="empty-hint">
          Reconnect to the server to link or unlink {providerName}.
        </p>
      )}
      {error && (
        <p className="error-text" role="alert">
          {error}
        </p>
      )}
      {confirmingUnlink && (
        <ConfirmDialog
          title="Unlink sign-in provider"
          message={`Unlink ${providerName}? You won't be able to sign in with it until you link it again; your password still works.`}
          confirmLabel="Unlink"
          error={unlinkError}
          busy={unlinking}
          onConfirm={handleUnlink}
          onCancel={() => setConfirmingUnlink(false)}
        />
      )}
    </section>
  );
}

function ApiTokensSection() {
  const [tokens, setTokens] = useState<ApiTokenMeta[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [readOnly, setReadOnly] = useState(false);
  const [creating, setCreating] = useState(false);
  const [newToken, setNewToken] = useState<string | null>(null);
  const [limits, setLimits] = useState(NO_LIMITS);
  const { vaults } = useVaults();

  const refresh = useCallback(() => {
    listApiTokens()
      .then((result) => {
        setTokens(result);
        setError(null);
      })
      .catch((err: unknown) => setError(errorMessage(err)));
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh]);

  async function handleCreate(event: FormEvent) {
    event.preventDefault();
    const trimmed = name.trim();
    if (!trimmed) return;
    setCreating(true);
    setError(null);
    try {
      const result = await createApiToken(trimmed, readOnly, limitsOf(limits));
      setNewToken(result.token);
      setName("");
      setReadOnly(false);
      setLimits(NO_LIMITS);
      refresh();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setCreating(false);
    }
  }

  async function handleRevoke(token: ApiTokenMeta) {
    await revokeApiToken(token.id);
    refresh();
  }

  return (
    <section className="settings-section">
      <h2>Personal API tokens</h2>

      {newToken && <OneTimeSecret label="New API token" value={newToken} />}

      <form onSubmit={handleCreate} className="settings-inline-form">
        <label className="rename-field">
          Name
          <input
            type="text"
            placeholder="e.g. laptop"
            value={name}
            onChange={(event) => setName(event.target.value)}
          />
        </label>
        <label className="settings-checkbox">
          <input
            type="checkbox"
            checked={readOnly}
            onChange={(event) => setReadOnly(event.target.checked)}
          />
          Read-only
        </label>
        <TokenLimitFields
          value={limits}
          onChange={setLimits}
          vaults={(vaults ?? []).map((vault) => vault.name)}
        />
        <button
          type="submit"
          className="btn btn-primary"
          disabled={creating || !name.trim()}
        >
          {creating ? "Generating..." : "Generate new token"}
        </button>
      </form>
      <p className="empty-hint">
        A read-only token can read notes and nothing else: no writes, no settings, no
        new tokens. A token for certain vaults can't change settings or make tokens
        either.
      </p>

      {error && (
        <p className="error-text" role="alert">
          {error}
        </p>
      )}

      {tokens.length === 0 ? (
        <p className="empty-hint">No API tokens yet.</p>
      ) : (
        <TokenList tokens={tokens} onRevoke={handleRevoke} />
      )}
    </section>
  );
}

/** The account list every admin section works from, loaded once for the
 * page. A non-admin's request 403s -- that's the signal those sections
 * hide themselves on, not a client-known `isAdmin` flag (see
 * `AuthContext`'s docstring for why). A reload keeps the list it has until
 * the new one lands, so a section never unmounts in between (the new
 * agent's dialog, with its one-time token, lives in one). */
function useAdminAccounts(): {
  accounts: AdminLoad<AccountSummary[]>;
  reload: () => void;
} {
  const [accounts, setAccounts] = useState<AdminLoad<AccountSummary[]>>({
    status: "loading",
  });

  const reload = useCallback(() => {
    listAccounts()
      .then((value) => setAccounts({ status: "ready", value }))
      .catch((err: unknown) =>
        setAccounts((current) =>
          current.status === "ready" ? current : adminLoadFailure(err),
        ),
      );
  }, []);

  useEffect(() => {
    reload();
  }, [reload]);

  return { accounts, reload };
}

function AdminSection({
  accounts,
  onChanged,
}: {
  accounts: AccountSummary[];
  onChanged: () => void;
}) {
  const { username: currentUsername } = useAuth();
  const [inviteToken, setInviteToken] = useState<string | null>(null);
  const [inviteError, setInviteError] = useState<string | null>(null);
  const [creatingInvite, setCreatingInvite] = useState(false);
  const [deactivateTarget, setDeactivateTarget] = useState<AccountSummary | null>(null);
  const [deactivating, setDeactivating] = useState(false);
  const [deactivateError, setDeactivateError] = useState<string | null>(null);
  // Accounts whose tokens are shown, by id: loaded only when asked for.
  const [shownTokens, setShownTokens] = useState<Set<number>>(new Set());

  async function handleCreateInvite() {
    setCreatingInvite(true);
    setInviteError(null);
    try {
      const result = await createInvite();
      setInviteToken(result.token);
    } catch (err) {
      setInviteError(errorMessage(err));
    } finally {
      setCreatingInvite(false);
    }
  }

  async function handleDeactivate() {
    if (!deactivateTarget) return;
    setDeactivating(true);
    setDeactivateError(null);
    try {
      await deactivateAccount(deactivateTarget.id);
      setDeactivateTarget(null);
      onChanged();
    } catch (err) {
      setDeactivateError(errorMessage(err));
    } finally {
      setDeactivating(false);
    }
  }

  function toggleTokens(id: number) {
    setShownTokens((current) => {
      const next = new Set(current);
      if (!next.delete(id)) next.add(id);
      return next;
    });
  }

  return (
    <section className="settings-section">
      <h2>Accounts (admin)</h2>

      {inviteToken && <OneTimeSecret label="New invite token" value={inviteToken} />}

      <button
        type="button"
        className="btn btn-primary"
        onClick={handleCreateInvite}
        disabled={creatingInvite}
      >
        {creatingInvite ? "Generating..." : "Generate invite"}
      </button>
      {inviteError && (
        <p className="error-text" role="alert">
          {inviteError}
        </p>
      )}

      <ul className="settings-list">
        {accounts.map((account) => {
          // `currentUsername` is only known when this session logged in on
          // this page load (see `AuthContext`'s docstring) -- after a
          // reload-restored session it's `null`, so self can't be
          // reliably excluded client-side. The backend itself still
          // rejects self-deactivation with a 403 either way (surfaced via
          // `deactivateError` above), so this is a UI nicety, not the
          // actual safety boundary.
          const isSelf =
            currentUsername !== null && account.username === currentUsername;
          // An agent's tokens live in the Agents section, with its form.
          const isPerson = account.can_sign_in;
          const tokensShown = shownTokens.has(account.id);
          return (
            <li key={account.id} className="settings-list-item">
              <div className="settings-list-item-main">
                <span className="settings-list-item-name">{account.username}</span>
                {account.is_admin && <span className="tag-pill">Admin</span>}
                {!isPerson && <span className="tag-pill">Agent</span>}
                <span className="tag-pill">
                  {account.is_active ? "Active" : "Inactive"}
                </span>
              </div>
              <div className="settings-row-actions">
                {isPerson && (
                  <button
                    type="button"
                    className="btn btn-sm"
                    aria-expanded={tokensShown}
                    aria-label={`Tokens of ${account.username}`}
                    onClick={() => toggleTokens(account.id)}
                  >
                    Tokens
                  </button>
                )}
                {account.is_active && !isSelf && (
                  <button
                    type="button"
                    className="btn btn-sm btn-danger-outline"
                    onClick={() => {
                      setDeactivateError(null);
                      setDeactivateTarget(account);
                    }}
                  >
                    Deactivate
                  </button>
                )}
              </div>
              {isPerson && tokensShown && (
                <div className="settings-list-item-detail">
                  <AccountTokens account={account} canCreate={false} />
                </div>
              )}
            </li>
          );
        })}
      </ul>

      {deactivateTarget && (
        <ConfirmDialog
          title="Deactivate account"
          message={`Deactivate "${deactivateTarget.username}"? This immediately revokes their session and API tokens. This can't be undone.`}
          confirmLabel="Deactivate"
          error={deactivateError}
          busy={deactivating}
          onConfirm={handleDeactivate}
          onCancel={() => setDeactivateTarget(null)}
        />
      )}
    </section>
  );
}

/** Android/Chrome in-app install control (R17). Shows only when a
 * `beforeinstallprompt` event has been captured and the app isn't already
 * installed -- iOS has no such event (that's the A2HS hint, U10). Exported
 * for a focused test that doesn't need the whole page's API mocks. */
export function InstallSection() {
  const installable = useSyncExternalStore(subscribeInstall, canInstall, () => false);

  if (!installable || isStandalone()) return null;

  return (
    <section className="settings-section">
      <h2>Install app</h2>
      <p className="empty-hint">
        Add Cerebrum to your home screen for a full-screen, app-like experience.
      </p>
      <button
        type="button"
        className="btn btn-primary"
        onClick={() => {
          void promptInstall();
        }}
      >
        Install
      </button>
    </section>
  );
}

const SETTINGS_QUERY_PARAMS = ["oidc_error"] as const;

const ACCOUNT_TAB = { id: "account", label: "Account" };
// A member who owns a vault manages who may use it (R26).
const ACCESS_TAB = { id: "access", label: "Access" };
// A member who maintains or owns a vault sets how its notes work (R2).
const PREFERENCES_TAB = { id: "preferences", label: "Preferences" };
// Whoever may write to a vault may restore what was deleted there.
const TRASH_TAB = { id: "trash", label: "Trash" };
const ADMIN_TABS = [
  ACCOUNT_TAB,
  ACCESS_TAB,
  PREFERENCES_TAB,
  { id: "vaults", label: "Vaults" },
  { id: "server", label: "Server" },
];

// `manages`, not `role`: a vault served read-only caps `role` at read, yet
// its owner still manages who may use it.
function ownsVault(vault: VaultInfo): boolean {
  return vault.manages === "owner";
}

// A maintainer sets a vault's preferences too, though only an owner decides
// who may use it. An admin counts as an owner of every vault.
function managesVault(vault: VaultInfo): boolean {
  return vault.manages === "owner" || vault.manages === "maintainer";
}

export function SettingsPage() {
  const { oidc_error: oidcError } = useOneShotSearchParams(SETTINGS_QUERY_PARAMS);
  // Says whether a provider is configured before the identity call
  // settles, so the section can show its loading state; the identity's own
  // `provider_name` covers a failed methods call.
  const methodsState = useAuthMethods();
  const [identity, setIdentity] = useState<IdentityState>("loading");

  const loadIdentity = useCallback(() => {
    getLinkedIdentity()
      .then((result) => setIdentity(result))
      .catch(() => setIdentity("error"));
  }, []);

  useEffect(() => {
    loadIdentity();
  }, [loadIdentity]);

  const providerName =
    (methodsState.status === "ready"
      ? methodsState.methods.oidc?.provider_name
      : null) ?? (typeof identity === "object" ? identity.provider_name : null);
  // Hidden only once the identity has loaded and says the password does
  // not sign this account in (KTD8); on a failed call, keep the section.
  const passwordUsable = typeof identity !== "object" || identity.password_usable;
  const linkError = oidcErrorMessage(oidcError);
  const { accounts, reload: reloadAccounts } = useAdminAccounts();
  // Bumped when a vault is created, removed or restored, so the access
  // section (which loads the vault list once) shows the change.
  const [vaultsVersion, setVaultsVersion] = useState(0);
  // Bumped when the instance settings are saved, so the activity log below
  // them shows the change.
  const [settingsVersion, setSettingsVersion] = useState(0);
  const settingsSaved = useCallback(() => setSettingsVersion((n) => n + 1), []);

  // The admin tabs appear once the accounts list has answered with anything
  // but a member's 403 (`hidden`): until then nothing says this account is
  // an admin, so a member never sees them flash up.
  const isAdmin = accounts.status === "ready" || accounts.status === "error";
  // A member (the accounts list said so with its 403) who owns a vault gets
  // the Access tab for those vaults, and one who maintains or owns a vault
  // the Preferences tab. An admin owns every vault and has the whole Access
  // tab, and Preferences for all, instead.
  const { vaults } = useVaults();
  const ownedVaults = accounts.status === "hidden" ? vaults.filter(ownsVault) : [];
  const managedVaults = vaults.filter(managesVault);
  // An admin also sets how notes work in a vault that they can't read, which
  // `useVaults` leaves out.
  const [everyVault, setEveryVault] = useState<VaultInfo[] | null>(null);
  const isListed = accounts.status === "ready";
  // biome-ignore lint/correctness/useExhaustiveDependencies: again after a change
  useEffect(() => {
    if (isListed) listVaults(true).then(setEveryVault, () => setEveryVault(null));
  }, [isListed, vaultsVersion, vaults]);
  const memberManages = accounts.status === "hidden" && managedVaults.length > 0;
  const writableVaults = vaults.filter((vault) => atLeast(vault.role, "write"));
  let tabs = [ACCOUNT_TAB];
  if (isAdmin) tabs = ADMIN_TABS;
  else if (memberManages) {
    tabs = [
      ACCOUNT_TAB,
      ...(ownedVaults.length > 0 ? [ACCESS_TAB] : []),
      PREFERENCES_TAB,
    ];
  }
  if (accounts.status !== "loading" && writableVaults.length > 0) {
    tabs = [...tabs, TRASH_TAB];
  }
  // The selected tab lives in the URL hash (`/settings#vaults`), so a link
  // opens it; an unknown one, or an admin tab for a member, shows Account.
  const location = useLocation();
  const navigate = useNavigate();
  const wanted = location.hash.slice(1);
  const active = tabs.some((tab) => tab.id === wanted) ? wanted : "account";
  const select = (id: string) =>
    navigate({ search: location.search, hash: id }, { replace: true });

  return (
    <div className="settings-page">
      <h1>Settings</h1>
      {linkError &&
        !providerName &&
        methodsState.status !== "loading" &&
        identity !== "loading" && (
          <p className="error-text" role="alert">
            {linkError}
          </p>
        )}
      {tabs.length > 1 && (
        <SettingsTabList tabs={tabs} active={active} onSelect={select} />
      )}
      <SettingsTabPanel id="account" active={active === "account"}>
        {passwordUsable && <ChangePasswordSection />}
        {providerName && (
          <SignInProviderSection
            providerName={providerName}
            identity={identity}
            initialError={linkError}
            onChanged={loadIdentity}
          />
        )}
        <ApiTokensSection />
        <AppearanceSection />
        <InstallSection />
      </SettingsTabPanel>
      {ownedVaults.length > 0 && (
        <SettingsTabPanel id="access" active={active === "access"}>
          <OwnedVaultAccessSection vaults={ownedVaults} providerName={providerName} />
        </SettingsTabPanel>
      )}
      {(memberManages || isAdmin) && (
        <SettingsTabPanel id="preferences" active={active === "preferences"}>
          {(everyVault ?? managedVaults).length > 0 ? (
            <>
              <NoteProblemsSection vaults={managedVaults} />
              <PropertiesSection vaults={managedVaults} />
              <VaultPreferencesSection
                vaults={everyVault?.filter(managesVault) ?? managedVaults}
              />
            </>
          ) : (
            <section className="settings-section">
              <h2>Vault preferences</h2>
              <p className="empty-hint">No vaults to show.</p>
            </section>
          )}
        </SettingsTabPanel>
      )}
      {writableVaults.length > 0 && (
        <SettingsTabPanel id="trash" active={active === "trash"}>
          {/* Loaded anew each time it is opened. */}
          {active === "trash" && <TrashSection vaults={writableVaults} />}
        </SettingsTabPanel>
      )}
      {isAdmin && (
        <>
          <SettingsTabPanel id="access" active={active === "access"}>
            {accounts.status === "ready" && (
              <AdminSection accounts={accounts.value} onChanged={reloadAccounts} />
            )}
            {accounts.status === "ready" && (
              <VaultAccessSection
                key={vaultsVersion}
                accounts={accounts.value}
                providerName={providerName}
              />
            )}
            <AgentsSection
              accounts={accounts}
              onRetry={reloadAccounts}
              onChanged={reloadAccounts}
            />
          </SettingsTabPanel>
          <SettingsTabPanel id="vaults" active={active === "vaults"}>
            <VaultsSection onChanged={() => setVaultsVersion((n) => n + 1)} />
          </SettingsTabPanel>
          <SettingsTabPanel id="server" active={active === "server"}>
            <InstanceSettingsSection onSaved={settingsSaved} />
            {accounts.status === "ready" && (
              <ActivitySection
                accounts={accounts.value}
                settingsVersion={settingsVersion}
              />
            )}
          </SettingsTabPanel>
        </>
      )}
    </div>
  );
}
