import { useCallback, useEffect, useId, useState } from "react";
import { errorMessage, getProperties } from "../../api/client";
import { vaultRefOf } from "../../lib/vaultRef";
import type { PropertyKey } from "../../types/note";
import type { VaultInfo } from "../../types/vault";
import { orNullWhenMissing } from "./adminLoad";

// The most the server gives.
const MOST_LISTED = 500;

/** The frontmatter keys the notes of each vault use, with how many notes have
 * each: a key spelled two ways shows here. */
export function PropertiesSection({ vaults }: { vaults: VaultInfo[] }) {
  const headingId = useId();
  if (vaults.length === 0) return null;
  return (
    <section className="settings-section" aria-labelledby={headingId}>
      <h2 id={headingId}>Properties in use</h2>
      <p className="empty-hint">
        The frontmatter keys of your notes. Search by them: <code>status:open</code>,{" "}
        <code>due&lt;2027-01-15</code>. A key that few notes have may be a typo.
      </p>
      {vaults.map((vault) => (
        <VaultProperties key={vault.name} vault={vault} />
      ))}
    </section>
  );
}

function VaultProperties({ vault }: { vault: VaultInfo }) {
  const ref = vaultRefOf(vault);
  const [keys, setKeys] = useState<PropertyKey[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    let current = true;
    setError(null);
    orNullWhenMissing(getProperties(ref, MOST_LISTED)).then(
      (found) => current && setKeys(found),
      (err) => current && setError(errorMessage(err)),
    );
    return () => {
      current = false;
    };
  }, [ref]);
  useEffect(load, [load]);

  if (error === null && keys === null) return null;
  return (
    <div className="settings-subsection">
      <h3 className="settings-subsection-title">{vault.name}</h3>
      {error !== null && (
        <div className="settings-load-error">
          <p className="error-text" role="alert">
            Could not load the properties: {error}
          </p>
          <button type="button" className="btn btn-sm" onClick={load}>
            Retry
          </button>
        </div>
      )}
      {keys?.length === MOST_LISTED && (
        <p className="empty-hint">Only the {MOST_LISTED} most used are shown.</p>
      )}
      {keys !== null &&
        (keys.length === 0 ? (
          <p className="empty-hint">No note has frontmatter.</p>
        ) : (
          <ul className="property-list">
            {keys.map(({ key, notes }) => (
              <li key={key}>
                <code>{key}</code> {notes} {notes === 1 ? "note" : "notes"}
              </li>
            ))}
          </ul>
        ))}
    </div>
  );
}
