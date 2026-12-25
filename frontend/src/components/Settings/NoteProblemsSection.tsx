import { useCallback, useEffect, useId, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { errorMessage, getNoteProblems } from "../../api/client";
import { noteRoute } from "../../lib/routes";
import { vaultRefOf } from "../../lib/vaultRef";
import type { NoteProblems } from "../../types/note";
import type { VaultInfo } from "../../types/vault";
import { orNullWhenMissing } from "./adminLoad";

interface VaultProblems {
  vault: VaultInfo;
  /** `null` when the server doesn't serve the vault right now. */
  problems: NoteProblems | null;
  error: string | null;
}

async function loadVault(vault: VaultInfo): Promise<VaultProblems> {
  try {
    const problems = await orNullWhenMissing(getNoteProblems(vaultRefOf(vault)));
    return { vault, problems, error: null };
  } catch (err) {
    return { vault, problems: null, error: errorMessage(err) };
  }
}

/** The notes the server can't read as it should, per vault, each with what
 * is wrong and a link to repair it. Not shown while there are none. */
export function NoteProblemsSection({ vaults }: { vaults: VaultInfo[] }) {
  const headingId = useId();
  const [loaded, setLoaded] = useState<VaultProblems[]>([]);
  const newestLoad = useRef(0);
  // The parent makes a new array on each render; load again only when the
  // vaults in it changed.
  const names = vaults.map((v) => v.name).join("\n");
  const current = useRef(vaults);
  current.current = vaults;

  // biome-ignore lint/correctness/useExhaustiveDependencies: `names` stands for the vaults
  const load = useCallback(() => {
    const request = ++newestLoad.current;
    Promise.all(current.current.map(loadVault)).then((answers) => {
      if (request === newestLoad.current) setLoaded(answers);
    });
  }, [names]);

  useEffect(() => {
    load();
    return () => {
      newestLoad.current++;
    };
  }, [load]);

  const shown = loaded.filter((v) => v.error !== null || (v.problems?.total ?? 0) > 0);
  if (shown.length === 0) return null;

  return (
    <section className="settings-section" aria-labelledby={headingId}>
      <h2 id={headingId}>Notes that need repair</h2>
      <p className="empty-hint">
        Cerebrum can't fully read these files. Until they are repaired they appear under
        their file name, without tags. One the server may not open is missing, or as it
        was when last read.
      </p>
      {shown.map(({ vault, problems, error }) => (
        <div key={vault.name} className="settings-subsection">
          <h3 className="settings-subsection-title">{vault.name}</h3>
          {error !== null && (
            <div className="settings-load-error">
              <p className="error-text" role="alert">
                Could not load the notes that need repair: {error}
              </p>
              <button type="button" className="btn btn-sm" onClick={load}>
                Retry
              </button>
            </div>
          )}
          {problems !== null && (
            <ul className="note-problem-list">
              {problems.notes.map((note) => (
                <li key={note.path} className="note-problem">
                  <Link to={noteRoute(vaultRefOf(vault), note.path)}>{note.path}</Link>
                  <pre>{note.error}</pre>
                </li>
              ))}
            </ul>
          )}
          {problems !== null && problems.total > problems.notes.length && (
            <p className="empty-hint">
              Showing the first {problems.notes.length} of {problems.total}.
            </p>
          )}
        </div>
      ))}
    </section>
  );
}
