import { history, undo } from "@codemirror/commands";
import { EditorState, type Extension } from "@codemirror/state";
import { EditorView } from "@codemirror/view";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MAIN_VAULT } from "../../lib/vaultRef";

// `uploadAttachment` hits the network (via `request()`), which isn't
// available in jsdom -- mock it so each test controls exactly when/how the
// upload settles. `errorMessage` is mocked too so tests can assert the
// paste handler passes its return value straight through to `onError`
// without depending on its real `Error`-vs-`String` branching.
vi.mock("../../api/client", () => ({
  uploadAttachment: vi.fn(),
  errorMessage: vi.fn((err: unknown) => `mocked: ${String(err)}`),
}));

import { errorMessage, uploadAttachment } from "../../api/client";
import { attachFilesExtension, attachFilesTo, hasPlaceholder } from "./attachFiles";

const mockUploadAttachment = vi.mocked(uploadAttachment);
const mockErrorMessage = vi.mocked(errorMessage);

// `EditorView.domEventHandlers({ paste(event, view) {...} })` returns a
// `ViewPlugin` instance whose constructor stashes the handlers object
// verbatim on `.domEventHandlers` (see @codemirror/view's ViewPlugin
// constructor) -- reaching in here lets the test call the `paste` handler
// directly with a constructed `EditorView` and a synthetic clipboard event,
// instead of trying to get jsdom to dispatch a real `ClipboardEvent` with a
// populated `DataTransfer` (which jsdom does not support).
function extractPasteHandler(
  extension: Extension,
): (event: unknown, view: EditorView) => boolean {
  const plugin = extension as unknown as {
    domEventHandlers?: { paste?: (event: unknown, view: EditorView) => boolean };
  };
  const paste = plugin.domEventHandlers?.paste;
  if (typeof paste !== "function") {
    // This reaches into `ViewPlugin`'s undocumented internal shape (no
    // public accessor exists for a domEventHandlers extension's own
    // handler map) -- if a future CodeMirror version changes it, fail
    // with a clear diagnosis here instead of every dependent test below
    // throwing a generic "cannot read properties of undefined".
    throw new Error(
      "extractPasteHandler: extension.domEventHandlers.paste is not a function -- " +
        "@codemirror/view's ViewPlugin internal shape may have changed.",
    );
  }
  return paste;
}

function createView(extension: Extension): EditorView {
  const state = EditorState.create({ doc: "", extensions: [extension] });
  return new EditorView({ state, parent: document.createElement("div") });
}

function fakeClipboardItem(type: string, file: File | null) {
  return { kind: file ? "file" : "string", type, getAsFile: () => file };
}

function fakePasteEvent(items: Array<{ type: string; getAsFile: () => File | null }>) {
  return {
    preventDefault: vi.fn(),
    clipboardData: { items },
  };
}

describe("attachFilesExtension", () => {
  let onError: ReturnType<typeof vi.fn<(msg: string | null) => void>>;
  let handler: (event: unknown, view: EditorView) => boolean;
  let view: EditorView;

  beforeEach(() => {
    onError = vi.fn<(msg: string | null) => void>();
    const extension = attachFilesExtension(
      attachFilesTo(MAIN_VAULT, "notes/a.md", onError),
    );
    handler = extractPasteHandler(extension);
    view = createView(extension);
  });

  afterEach(() => {
    view.destroy();
    vi.clearAllMocks();
  });

  it("inserts a placeholder synchronously and calls uploadAttachment for an image paste", () => {
    mockUploadAttachment.mockReturnValue(new Promise(() => {}));
    const file = new File(["binary"], "image.png", { type: "image/png" });
    const event = fakePasteEvent([fakeClipboardItem("image/png", file)]);

    const result = handler(event, view);

    expect(result).toBe(true);
    expect(event.preventDefault).toHaveBeenCalled();
    expect(view.state.doc.toString()).toMatch(/^!\[Uploading\.\.\.\]\(uploading:.+\)$/);
    expect(mockUploadAttachment).toHaveBeenCalledWith(
      MAIN_VAULT,
      "notes/a.md",
      file,
      "image/png",
    );
  });

  it("replaces the placeholder with the real markdown image syntax on successful upload", async () => {
    let resolveUpload!: (result: { path: string }) => void;
    mockUploadAttachment.mockReturnValue(
      new Promise((resolve) => {
        resolveUpload = resolve;
      }),
    );
    const file = new File(["binary"], "image.png", { type: "image/png" });
    handler(fakePasteEvent([fakeClipboardItem("image/png", file)]), view);
    const placeholder = view.state.doc.toString();

    resolveUpload({ path: "notes/attachments/image.png" });

    await vi.waitFor(() => {
      expect(view.state.doc.toString()).toBe("![](notes/attachments/image.png)");
    });
    expect(view.state.doc.toString()).not.toContain(placeholder);
  });

  it("encodes an attachment path with spaces so the image still shows", async () => {
    mockUploadAttachment.mockResolvedValue({ path: "My Note.attachments/image.png" });
    const file = new File(["binary"], "image.png", { type: "image/png" });
    handler(fakePasteEvent([fakeClipboardItem("image/png", file)]), view);

    await vi.waitFor(() => {
      expect(view.state.doc.toString()).toBe("![](My%20Note.attachments/image.png)");
    });
  });

  it("removes the placeholder and reports the error message on a failed upload", async () => {
    let rejectUpload!: (err: unknown) => void;
    mockUploadAttachment.mockReturnValue(
      new Promise((_resolve, reject) => {
        rejectUpload = reject;
      }),
    );
    const file = new File(["binary"], "image.png", { type: "image/png" });
    handler(fakePasteEvent([fakeClipboardItem("image/png", file)]), view);

    rejectUpload(new Error("upload failed"));

    await vi.waitFor(() => {
      expect(view.state.doc.toString()).toBe("");
    });
    expect(mockErrorMessage).toHaveBeenCalledWith(new Error("upload failed"));
    expect(onError).toHaveBeenLastCalledWith("mocked: Error: upload failed");
  });

  it("takes every pasted file, but only the image of something copied", () => {
    mockUploadAttachment.mockReturnValue(new Promise(() => {}));
    const files = [
      fakeClipboardItem("application/pdf", new File(["a"], "a.pdf")),
      fakeClipboardItem("image/png", new File(["b"], "b.png", { type: "image/png" })),
      fakeClipboardItem("image/png", new File(["c"], "c.png", { type: "image/png" })),
    ];
    handler(fakePasteEvent(files), view);
    expect(mockUploadAttachment).toHaveBeenCalledTimes(3);
    handler(fakePasteEvent([fakeClipboardItem("text/html", null), ...files]), view);
    expect(mockUploadAttachment).toHaveBeenCalledTimes(4);
  });

  it("never brings the placeholder back with undo", async () => {
    view.destroy();
    const uploads = vi.fn();
    const extension = attachFilesExtension(
      attachFilesTo(MAIN_VAULT, "notes/a.md", onError, uploads),
    );
    view = new EditorView({ doc: "text", extensions: [history(), extension] });
    mockUploadAttachment.mockResolvedValue({ path: "a.png" });
    const file = new File(["b"], "b.png", { type: "image/png" });
    handler = extractPasteHandler(extension);
    handler(fakePasteEvent([fakeClipboardItem("image/png", file)]), view);
    expect(hasPlaceholder(view.state.doc.toString())).toBe(true);
    await vi.waitFor(() => expect(uploads.mock.calls).toEqual([[1], [-1]]));
    expect(view.state.doc.toString()).toBe("![](a.png)text");
    undo(view);
    expect(view.state.doc.toString()).toBe("text");
  });

  it("does not intercept a non-image paste", () => {
    const event = fakePasteEvent([fakeClipboardItem("text/plain", null)]);

    const result = handler(event, view);

    expect(result).toBe(false);
    expect(event.preventDefault).not.toHaveBeenCalled();
    expect(mockUploadAttachment).not.toHaveBeenCalled();
    expect(view.state.doc.toString()).toBe("");
  });

  it("is a no-op if the placeholder is no longer present when the upload resolves", async () => {
    let resolveUpload!: (result: { path: string }) => void;
    mockUploadAttachment.mockReturnValue(
      new Promise((resolve) => {
        resolveUpload = resolve;
      }),
    );
    const file = new File(["binary"], "image.png", { type: "image/png" });
    handler(fakePasteEvent([fakeClipboardItem("image/png", file)]), view);

    // Simulate the user clearing the placeholder before the upload settles.
    view.dispatch({
      changes: {
        from: 0,
        to: view.state.doc.length,
        insert: "something else entirely",
      },
    });

    resolveUpload({ path: "notes/attachments/image.png" });

    // Flush the microtask queue for the resolved promise's .then callback,
    // then assert the doc was left untouched by it. A microtask flush
    // (not a setTimeout macrotask) is all that's needed here -- there's
    // exactly one pending `.then` continuation to let run.
    await Promise.resolve();
    expect(view.state.doc.toString()).toBe("something else entirely");
  });

  it("links a document under its name, and says which file it doesn't take", async () => {
    mockUploadAttachment.mockResolvedValue({ path: "a.attachments/f00.csv" });
    // Windows calls it an Excel file.
    const csv = new File(["a,b"], "sales [2026].csv", {
      type: "application/vnd.ms-excel",
    });
    const zip = new File(["PK"], "all.zip", { type: "application/zip" });
    handler(
      fakePasteEvent([
        fakeClipboardItem(csv.type, csv),
        fakeClipboardItem(zip.type, zip),
      ]),
      view,
    );
    await vi.waitFor(() => {
      expect(view.state.doc.toString()).toBe(
        "[sales \\[2026\\].csv](a.attachments/f00.csv)\n",
      );
    });
    expect(mockUploadAttachment).toHaveBeenCalledTimes(1);
    expect(mockUploadAttachment.mock.calls[0][3]).toBe("text/csv");
    expect(onError).toHaveBeenLastCalledWith(
      expect.stringContaining("all.zip can't be attached"),
    );
  });

  it("takes only the image of a copied table", () => {
    mockUploadAttachment.mockReturnValue(new Promise(() => {}));
    const image = new File(["x"], "image.png", { type: "image/png" });
    const other = new File(["x"], "table.csv", { type: "text/csv" });
    handler(
      fakePasteEvent([
        fakeClipboardItem("text/html", null),
        fakeClipboardItem("text/csv", other),
        fakeClipboardItem("image/png", image),
      ]),
      view,
    );
    expect(mockUploadAttachment).toHaveBeenCalledTimes(1);
    expect(mockUploadAttachment.mock.calls[0][2]).toBe(image);
  });
});
