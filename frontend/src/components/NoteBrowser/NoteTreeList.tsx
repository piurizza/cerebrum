import { useId } from "react";
import { NavLink } from "react-router-dom";
import { useVault } from "../../context/VaultContext";
import type { TreeNode } from "../../lib/noteTree";
import { noteRoute } from "../../lib/routes";

interface NoteTreeListProps {
  nodes: TreeNode[];
  duplicateTitles: Set<string>;
  collapsedFolders: Set<string>;
  onToggleFolder: (folderPath: string) => void;
  /** Left out where folders can't be renamed. */
  onRenameFolder?: (folderPath: string) => void;
}

export function NoteTreeList({
  nodes,
  duplicateTitles,
  collapsedFolders,
  onToggleFolder,
  onRenameFolder,
}: NoteTreeListProps) {
  const vault = useVault();
  const listId = useId();
  return (
    <ul className="note-tree">
      {nodes.map((node, index) => {
        if (node.type === "folder") {
          const isCollapsed = collapsedFolders.has(node.folderPath);
          return (
            <li key={`folder:${node.folderPath}`}>
              <div className="note-folder-row">
                <button
                  type="button"
                  className="note-folder"
                  onClick={() => onToggleFolder(node.folderPath)}
                  aria-expanded={!isCollapsed}
                >
                  <span
                    className={
                      isCollapsed ? "folder-caret" : "folder-caret is-expanded"
                    }
                  >
                    {"▸"}
                  </span>
                  {node.name}
                </button>
                {onRenameFolder && (
                  <button
                    type="button"
                    className="note-folder-rename"
                    aria-label={`Rename folder ${node.folderPath}`}
                    title="Rename folder"
                    onClick={() => onRenameFolder(node.folderPath)}
                  >
                    ✎
                  </button>
                )}
              </div>
              {!isCollapsed && (
                <NoteTreeList
                  nodes={node.children}
                  duplicateTitles={duplicateTitles}
                  collapsedFolders={collapsedFolders}
                  onToggleFolder={onToggleFolder}
                  onRenameFolder={onRenameFolder}
                />
              )}
            </li>
          );
        }

        const { note } = node;
        // The text found describes the link; as part of its name, a screen
        // reader would read all of it for every result.
        const nameId = `${listId}-${index}`;
        const snippet = "snippet" in note ? note.snippet : null;
        return (
          <li key={note.path}>
            <NavLink
              to={noteRoute(vault, note.path)}
              title={note.path}
              aria-labelledby={snippet ? nameId : undefined}
              aria-describedby={snippet ? `${nameId}-text` : undefined}
              className={({ isActive }) =>
                isActive ? "note-link is-active" : "note-link"
              }
            >
              <span id={nameId} className="note-link-name">
                <span className="note-title">{note.title}</span>
                {duplicateTitles.has(note.title) && (
                  <span className="note-path-hint">{note.path}</span>
                )}
                {"superseded_by" in note && note.superseded_by && (
                  <span className="note-replaced">
                    Replaced by {note.superseded_by}
                  </span>
                )}
              </span>
              {snippet && (
                <span id={`${nameId}-text`} className="note-snippet">
                  {snippet}
                </span>
              )}
            </NavLink>
          </li>
        );
      })}
    </ul>
  );
}
