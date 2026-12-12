import { autocompletion } from "@codemirror/autocomplete";
import { markdown } from "@codemirror/lang-markdown";
import CodeMirror from "@uiw/react-codemirror";
import { useMemo, useState } from "react";
import { useNotes } from "../../context/NotesContext";
import { useTheme } from "../../context/ThemeContext";
import type { VaultRef } from "../../lib/vaultRef";
import { imagePasteExtension } from "./imagePaste";
import { noteLinkCompletionSource } from "./noteLinkCompletion";

interface MarkdownEditorProps {
  /** The vault the note was opened in: pasted images upload there, and
   * its link format applies. */
  vault: VaultRef;
  value: string;
  onChange: (value: string) => void;
  currentPath: string;
  /** Freezes the editor in place (no keystrokes accepted) without
   * unmounting it or touching `value` -- used when a live offline
   * transition happens mid-edit (KTD6), so an in-progress unsaved draft
   * stays visible and copyable instead of being discarded or navigated
   * away from. Defaults to `false`. */
  readOnly?: boolean;
  /** Whether pasting an image uploads it. An image upload is a direct
   * write, which an account that may only propose changes can't make, so
   * it passes `false` and a paste does nothing special. Defaults to `true`. */
  uploads?: boolean;
}

export function MarkdownEditor({
  vault,
  value,
  onChange,
  currentPath,
  readOnly = false,
  uploads = true,
}: MarkdownEditorProps) {
  const { theme } = useTheme();
  const { notes } = useNotes();
  const [pasteError, setPasteError] = useState<string | null>(null);

  const extensions = useMemo(
    () => [
      markdown(),
      autocompletion({
        override: [noteLinkCompletionSource(vault, notes, currentPath)],
      }),
      // Omitted entirely when `readOnly` -- CodeMirror's `readOnly` facet
      // is opt-in per extension (consulted by commands that implement
      // editing, not enforced automatically), and this extension's own
      // `paste` domEventHandler never checked it. Left wired in, pasting an
      // image into a frozen offline draft (KTD6) still fired a real
      // `uploadAttachment()` POST and mutated the "preserved" draft via
      // placeholder insert/remove -- exactly what R3 says must not happen
      // while offline (review finding #2, 2026-08-31 code review).
      ...(readOnly || !uploads
        ? []
        : [imagePasteExtension(vault, currentPath, setPasteError)]),
    ],
    [vault, notes, currentPath, readOnly, uploads],
  );

  return (
    <>
      {pasteError && (
        <p className="error-text image-paste-error" role="alert">
          {pasteError}
        </p>
      )}
      <CodeMirror
        value={value}
        extensions={extensions}
        onChange={onChange}
        height="100%"
        theme={theme}
        readOnly={readOnly}
      />
    </>
  );
}
