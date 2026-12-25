import { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { errorMessage, getProposals } from "../api/client";
import { useVaults } from "../context/VaultContext";
import { formatTimestamp } from "../lib/formatDate";
import { describeKind, describeState } from "../lib/proposals";
import { vaultRoute } from "../lib/routes";
import type { Proposals } from "../types/note";

/** The changes that wait for someone with write access, and what became of
 * the last ones: everyone's for who may write, otherwise one's own. */
export function ProposalsPage() {
  const { vault } = useVaults();
  const [open, setOpen] = useState<Proposals | null>(null);
  const [decided, setDecided] = useState<Proposals | null>(null);
  const [error, setError] = useState<string | null>(null);
  const newestLoad = useRef(0);

  const load = useCallback(async () => {
    const request = ++newestLoad.current;
    try {
      const [waiting, done] = await Promise.all([
        getProposals(vault, "open"),
        getProposals(vault, "decided"),
      ]);
      if (request !== newestLoad.current) return;
      setOpen(waiting);
      setDecided(done);
      setError(null);
    } catch (err) {
      if (request === newestLoad.current) setError(errorMessage(err));
    }
  }, [vault]);

  useEffect(() => {
    void load();
    return () => {
      newestLoad.current++;
    };
  }, [load]);

  function list({ proposals, total }: Proposals) {
    return (
      <>
        <ul className="settings-list">
          {proposals.map((proposal) => (
            <li key={proposal.id} className="settings-list-item">
              <div className="settings-list-item-main review-note">
                <Link to={vaultRoute(vault, `/proposals/${proposal.id}`)}>
                  {proposal.path}
                </Link>
              </div>
              <div className="settings-list-item-meta">
                <span>
                  {describeKind(proposal)} by {proposal.author},{" "}
                  {formatTimestamp(proposal.updated_at)}
                </span>
                {proposal.state !== "open" && <span>{describeState(proposal)}</span>}
              </div>
            </li>
          ))}
        </ul>
        {total > proposals.length && (
          <p className="empty-hint">
            Showing the last {proposals.length} of {total}.
          </p>
        )}
      </>
    );
  }

  return (
    <div className="tasks-page">
      <h1>Proposals</h1>
      {error !== null && (
        <div className="settings-load-error">
          <p className="error-text" role="alert">
            Could not load the proposals: {error}
          </p>
          <button type="button" className="btn btn-sm" onClick={() => void load()}>
            Retry
          </button>
        </div>
      )}
      {open === null && error === null && (
        <p className="loading-indicator">Loading...</p>
      )}
      {open !== null && (
        <section className="task-group">
          <h2 className="task-group-title">Waiting</h2>
          {open.total === 0 ? (
            <p className="empty-hint">
              Nothing is waiting. A change by someone with <em>propose</em> access is
              listed here until someone with write access accepts or rejects it.
            </p>
          ) : (
            list(open)
          )}
        </section>
      )}
      {decided !== null && decided.total > 0 && (
        <section className="task-group">
          <h2 className="task-group-title">Decided</h2>
          {list(decided)}
        </section>
      )}
    </div>
  );
}
