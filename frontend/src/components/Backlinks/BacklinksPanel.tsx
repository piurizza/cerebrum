import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { getBacklinks } from "../../api/client";
import { useVault } from "../../context/VaultContext";
import { noteRoute } from "../../lib/routes";
import type { NoteMeta } from "../../types/note";

interface BacklinksPanelProps {
  path: string;
}

export function BacklinksPanel({ path }: BacklinksPanelProps) {
  const vault = useVault();
  const [backlinks, setBacklinks] = useState<NoteMeta[]>([]);

  useEffect(() => {
    getBacklinks(vault, path).then(setBacklinks).catch(console.error);
  }, [vault, path]);

  if (backlinks.length === 0) {
    return <p className="empty-hint">No backlinks yet.</p>;
  }

  return (
    <ul className="note-list">
      {backlinks.map((note) => (
        <li key={note.path}>
          <Link
            className="note-link"
            to={noteRoute(vault, note.path)}
            title={note.path}
          >
            <span className="note-title">{note.title}</span>
          </Link>
        </li>
      ))}
    </ul>
  );
}
