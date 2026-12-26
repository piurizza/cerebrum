import { autocompletion } from "@codemirror/autocomplete";
import { markdown } from "@codemirror/lang-markdown";
import { search } from "@codemirror/search";
import { EditorView } from "@codemirror/view";
import CodeMirror from "@uiw/react-codemirror";
import { useMemo, useRef, useState } from "react";
import { useNotes } from "../../context/NotesContext";
import { useTheme } from "../../context/ThemeContext";
import { MOBILE_QUERY, useMediaQuery } from "../../hooks/useMediaQuery";
import type { VaultRef } from "../../lib/vaultRef";
import { ACCEPTED_FILES, attachFilesExtension, attachFilesTo } from "./attachFiles";
import { editorTheme } from "./editorTheme";
import { noteLinkCompletionSource } from "./noteLinkCompletion";

interface MarkdownEditorProps {
  /** The vault the note was opened in: attached files upload there, and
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
  /** Whether files can be attached. An upload is a direct
   * write, which an account that may only propose changes can't make, so
   * it passes `false` and a paste does nothing special. Defaults to `true`. */
  uploads?: boolean;
  /** Called with 1 when a file starts to upload and -1 when that ends. Until
   * then its place in the text is held by a placeholder (`hasPlaceholder`), which
   * only this editor can replace. */
  onUploads?: (change: 1 | -1) => void;
}

export function MarkdownEditor({
  vault,
  value,
  onChange,
  currentPath,
  readOnly = false,
  uploads = true,
  onUploads,
}: MarkdownEditorProps) {
  const { theme } = useTheme();
  const isMobile = useMediaQuery(MOBILE_QUERY);
  const { notes } = useNotes();
  const [attachError, setAttachError] = useState<string | null>(null);
  const viewRef = useRef<EditorView | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const canAttach = uploads && !readOnly;
  const attach = useMemo(
    () =>
      canAttach ? attachFilesTo(vault, currentPath, setAttachError, onUploads) : null,
    [vault, currentPath, canAttach, onUploads],
  );

  const extensions = useMemo(
    () => [
      markdown(),
      editorTheme(theme),
      // Named here, or an open find panel closes when any of these change.
      search(),
      // The line being written stays clear of the note's bars, which the text
      // goes under when the page scrolls.
      EditorView.scrollMargins.of((view) => {
        const note = view.dom.closest(".note-editor");
        const height = (bar: string) =>
          note?.querySelector<HTMLElement>(bar)?.offsetHeight ?? 0;
        return {
          top: height(".note-path-header"),
          bottom: height(".note-editor-foot"),
        };
      }),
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
      ...(attach ? [attachFilesExtension(attach)] : []),
    ],
    [theme, vault, notes, currentPath, attach],
  );

  // The same object until it changes, as a new one sets the editor up again. A
  // phone has no room to spare for them.
  const basicSetup = useMemo(
    () => ({ lineNumbers: !isMobile, foldGutter: !isMobile }),
    [isMobile],
  );

  return (
    <>
      {attach && (
        <div className="editor-attach">
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => inputRef.current?.click()}
          >
            Attach a file
          </button>
          <input
            ref={inputRef}
            type="file"
            hidden
            multiple
            accept={ACCEPTED_FILES}
            aria-label="Files to attach"
            onChange={(event) => {
              const files = [...(event.target.files ?? [])];
              // So that the same file can be chosen again.
              event.target.value = "";
              if (viewRef.current && files.length > 0) attach(viewRef.current, files);
            }}
          />
        </div>
      )}
      {attachError && (
        <p className="error-text" role="alert">
          {attachError}
        </p>
      )}
      <CodeMirror
        value={value}
        extensions={extensions}
        onChange={onChange}
        height="100%"
        theme="none"
        basicSetup={basicSetup}
        readOnly={readOnly}
        onCreateEditor={(view) => {
          viewRef.current = view;
        }}
      />
    </>
  );
}
