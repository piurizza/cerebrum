import { type Extension, Transaction } from "@codemirror/state";
import { EditorView } from "@codemirror/view";
import { errorMessage, uploadAttachment } from "../../api/client";
import { formatLinkTarget } from "../../lib/noteContent";
import type { VaultRef } from "../../lib/vaultRef";

const OFFICE = "application/vnd.openxmlformats-officedocument.";

/** What the server takes, by file extension. Not `file.type`: Windows calls a CSV
 * file an Excel one. */
const CONTENT_TYPES: Record<string, string> = {
  png: "image/png",
  jpg: "image/jpeg",
  jpeg: "image/jpeg",
  gif: "image/gif",
  webp: "image/webp",
  pdf: "application/pdf",
  docx: `${OFFICE}wordprocessingml.document`,
  xlsx: `${OFFICE}spreadsheetml.sheet`,
  pptx: `${OFFICE}presentationml.presentation`,
  csv: "text/csv",
};

/** For the file picker. */
export const ACCEPTED_FILES = Object.keys(CONTENT_TYPES)
  .map((extension) => `.${extension}`)
  .join(",");

function contentType(file: File): string | null {
  const extension = file.name.split(".").pop()?.toLowerCase() ?? "";
  // A pasted image may have no name.
  return (
    CONTENT_TYPES[extension] ?? (file.type.startsWith("image/") ? file.type : null)
  );
}

function pastedFiles(items: DataTransferItemList | undefined): File[] {
  if (!items) return [];
  const all = [...items];
  const files = all.filter((item) => item.kind === "file");
  // A copied table, page or picture comes as formatted text too, with an image
  // of itself, and perhaps other files.
  const isCopy = all.some((item) => /^text\/(html|rtf)$/.test(item.type));
  const image = files.find((item) => item.type.startsWith("image/"));
  const wanted = isCopy && image ? [image] : files;
  return wanted.flatMap((item) => item.getAsFile() ?? []);
}

// Replaces the placeholder's exact text wherever it currently sits in the
// document -- not at the position it was inserted at -- since the upload is
// async and the user may have kept typing (or deleted the placeholder
// entirely) before it resolves. Doing nothing when the placeholder is gone
// is deliberate: the user already removed it, so there is nothing left to
// mutate, and re-inserting text would surprise them.
function replacePlaceholder(
  view: EditorView,
  placeholder: string,
  replacement: string,
): void {
  const doc = view.state.doc.toString();
  const from = doc.indexOf(placeholder);
  if (from === -1) return;
  // Two steps, and the placeholder in none of them to undo: undoing would bring
  // it back, with no upload to replace it any more.
  view.dispatch({
    changes: { from, to: from + placeholder.length },
    annotations: Transaction.addToHistory.of(false),
  });
  if (replacement) view.dispatch({ changes: { from, insert: replacement } });
}

/** `text` without the placeholders of files that never came. */
export function withoutPlaceholders(text: string): string {
  return text.replace(/!?\[Uploading\.\.\.\]\(uploading:[0-9a-f-]+\)\n?/g, "");
}

/** Whether `text` has a placeholder of a file that is on its way. */
export function hasPlaceholder(text: string): boolean {
  return /\[Uploading\.\.\.\]\(uploading:[^)]+\)/.test(text);
}

export type AttachFiles = (view: EditorView, files: File[], at?: number) => void;

/** Uploads files to `vault` and puts each in the note: an image to show, anything
 * else as a link. A placeholder is there at once, and becomes the real markdown, or
 * goes away when the upload fails. */
export function attachFilesTo(
  vault: VaultRef,
  notePath: string,
  onError: (msg: string | null) => void,
  /** Called with 1 when an upload starts and -1 when it ends. */
  onUploads: (change: 1 | -1) => void = () => {},
): AttachFiles {
  return (view, files, at) => {
    // An error of an earlier try would look like this one's.
    onError(null);
    const errors: string[] = [];
    function fail(message: string) {
      errors.push(message);
      onError(errors.join(" "));
    }
    let position = at ?? view.state.selection.main.head;
    for (const file of files) {
      const type = contentType(file);
      if (type === null) {
        fail(
          `${file.name} can't be attached: only images, PDF, Word, Excel, PowerPoint and CSV files can.`,
        );
        continue;
      }
      const isImage = type.startsWith("image/");
      const label = isImage ? "" : file.name.replace(/[[\]\\]/g, "\\$&");
      const placeholder = `${isImage ? "!" : ""}[Uploading...](uploading:${crypto.randomUUID()})`;
      const inserted = files.length > 1 ? `${placeholder}\n` : placeholder;
      view.dispatch({
        changes: { from: position, insert: inserted },
        annotations: Transaction.addToHistory.of(false),
      });
      position += inserted.length;

      onUploads(1);
      uploadAttachment(vault, notePath, file, type)
        .then((result) => {
          replacePlaceholder(
            view,
            placeholder,
            `${isImage ? "!" : ""}[${label}](${formatLinkTarget(result.path)})`,
          );
        })
        .catch((err: unknown) => {
          replacePlaceholder(view, placeholder, "");
          fail(errorMessage(err));
        })
        .finally(() => onUploads(-1));
    }
  };
}

/** Attaches files that are pasted, or dropped on the text. Anything else goes the
 * editor's usual way. */
export function attachFilesExtension(attach: AttachFiles): Extension {
  return EditorView.domEventHandlers({
    paste(event, view) {
      const files = pastedFiles(event.clipboardData?.items);
      if (files.length === 0) return false;
      event.preventDefault();
      attach(view, files);
      return true;
    },
    drop(event, view) {
      const files = [...(event.dataTransfer?.files ?? [])];
      if (files.length === 0) return false;
      // Or the browser opens the file and leaves the note.
      event.preventDefault();
      const at = view.posAtCoords({ x: event.clientX, y: event.clientY });
      attach(view, files, at ?? undefined);
      return true;
    },
  });
}
