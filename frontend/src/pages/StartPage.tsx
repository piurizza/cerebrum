import { Navigate } from "react-router-dom";
import { useNotes } from "../context/NotesContext";
import { useVault } from "../context/VaultContext";
import { useHomeNote } from "../hooks/useHomeNote";
import { noteRoute } from "../lib/routes";
import { HomePage } from "./HomePage";

/** What the vault's front address shows: the note the server names as the
 * vault's `home_note`, or the tag browser when there is none -- or when
 * that note isn't in the vault (renamed, deleted, a typo), so the front
 * page never turns into a "not found". The tag browser stays reachable at
 * `/tags` either way. */
export function StartPage() {
  const vault = useVault();
  const homeNote = useHomeNote();
  const { notes, loading } = useNotes();
  if (homeNote && !loading && notes.some((note) => note.path === homeNote)) {
    return <Navigate to={noteRoute(vault, homeNote)} replace />;
  }
  return <HomePage />;
}
