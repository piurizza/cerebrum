import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { MAIN_VAULT } from "../../lib/vaultRef";
import { makeNoteMeta } from "../../test/factories";
import type { NoteMeta } from "../../types/note";

// The real `CodeMirror` component paints via a canvas-adjacent editing
// surface that jsdom can't fully drive, and its own internals aren't what
// this test is responsible for -- stub it as a prop-capturing component so
// the test can assert exactly what `MarkdownEditor` computed and passed
// down (matching the `NoteGraph.test.tsx` pattern for `react-force-graph-2d`).
// biome-ignore lint/suspicious/noExplicitAny: captured props mirror whatever shape MarkdownEditor passes; typing them narrowly would just re-describe react-codemirror's own prop surface.
let capturedProps: any = null;
vi.mock("@uiw/react-codemirror", () => ({
  // biome-ignore lint/suspicious/noExplicitAny: see capturedProps above.
  default: (props: any) => {
    capturedProps = props;
    return null;
  },
}));

const mockUseNotes =
  vi.fn<() => { notes: NoteMeta[]; error: string | null; refreshNotes: () => void }>();
vi.mock("../../context/NotesContext", () => ({
  useNotes: () => mockUseNotes(),
}));

const mockUseTheme = vi.fn<() => { theme: string; toggleTheme: () => void }>();
vi.mock("../../context/ThemeContext", () => ({
  useTheme: () => mockUseTheme(),
}));

// `attachFilesTo`/`noteLinkCompletionSource` have their own dedicated
// test files (attachFiles.test.ts, noteLinkCompletion.test.ts) -- here they're
// stubbed to sentinel values so this file can assert on *wiring* (are they
// called with the right notes/path, does their result land in the
// extensions array) without re-testing their internals.
const mockAttach = vi.fn();
const mockAttachFilesTo = vi.fn((..._args: unknown[]) => mockAttach);
vi.mock("./attachFiles", () => ({
  ACCEPTED_FILES: ".pdf",
  attachFilesTo: (...args: unknown[]) => mockAttachFilesTo(...args),
  attachFilesExtension: () => "attach-files-extension",
}));

const mockNoteLinkCompletionSource = vi.fn((..._args: unknown[]) => "note-link-source");
vi.mock("./noteLinkCompletion", () => ({
  noteLinkCompletionSource: (...args: unknown[]) =>
    mockNoteLinkCompletionSource(...args),
}));

import { MarkdownEditor } from "./MarkdownEditor";

const notes: NoteMeta[] = [
  makeNoteMeta("notes/a.md", "A"),
  makeNoteMeta("notes/b.md", "B"),
];

beforeEach(() => {
  capturedProps = null;
  mockUseNotes.mockReset();
  mockUseNotes.mockReturnValue({ notes, error: null, refreshNotes: vi.fn() });
  mockUseTheme.mockReset();
  mockUseTheme.mockReturnValue({ theme: "light", toggleTheme: vi.fn() });
  mockAttachFilesTo.mockClear();
  mockNoteLinkCompletionSource.mockClear();
});

describe("MarkdownEditor", () => {
  it("passes value and onChange through to CodeMirror unchanged", () => {
    const onChange = vi.fn();

    render(
      <MarkdownEditor
        vault={MAIN_VAULT}
        value="hello world"
        onChange={onChange}
        currentPath="notes/a.md"
      />,
    );

    expect(capturedProps.value).toBe("hello world");
    expect(capturedProps.onChange).toBe(onChange);
    // Its own look comes with the extensions (editorTheme).
    expect(capturedProps.theme).toBe("none");
    expect(capturedProps.readOnly).toBe(false);
  });

  it("threads readOnly through to CodeMirror, defaulting to false when omitted", () => {
    render(
      <MarkdownEditor
        vault={MAIN_VAULT}
        value=""
        onChange={vi.fn()}
        currentPath="notes/a.md"
      />,
    );
    expect(capturedProps.readOnly).toBe(false);

    render(
      <MarkdownEditor
        vault={MAIN_VAULT}
        value=""
        onChange={vi.fn()}
        currentPath="notes/a.md"
        readOnly
      />,
    );
    expect(capturedProps.readOnly).toBe(true);
  });

  it("offers no attaching when uploads are off, keeping the editor writable", () => {
    render(
      <MarkdownEditor
        vault={MAIN_VAULT}
        value=""
        onChange={vi.fn()}
        currentPath="notes/a.md"
        uploads={false}
      />,
    );

    expect(capturedProps.readOnly).toBe(false);
    expect(capturedProps.extensions).toHaveLength(4);
    expect(mockAttachFilesTo).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Attach a file" })).toBeNull();
  });

  it("wires the extensions array from the current notes list and note path", () => {
    render(
      <MarkdownEditor
        vault={MAIN_VAULT}
        value=""
        onChange={vi.fn()}
        currentPath="notes/a.md"
      />,
    );

    // markdown(), autocompletion({ override: [noteLinkCompletionSource(...)] }),
    // attachFilesExtension(...), the look (editorTheme) and the margins that keep
    // the caret clear of the note's bars -- five entries wired in.
    expect(capturedProps.extensions).toHaveLength(5);
    expect(mockNoteLinkCompletionSource).toHaveBeenCalledWith(
      MAIN_VAULT,
      notes,
      "notes/a.md",
    );
    expect(mockAttachFilesTo).toHaveBeenCalledWith(
      MAIN_VAULT,
      "notes/a.md",
      expect.any(Function),
      undefined,
    );
  });

  it("renders the error banner with role=alert when a paste error is surfaced", () => {
    render(
      <MarkdownEditor
        vault={MAIN_VAULT}
        value=""
        onChange={vi.fn()}
        currentPath="notes/a.md"
      />,
    );
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();

    // `attachFilesTo`'s third argument is the `onError` callback
    // `MarkdownEditor` wires to its own error state -- invoke it the same
    // way the real extension would on a failed upload.
    const onError = mockAttachFilesTo.mock.calls[0][2] as (msg: string | null) => void;
    act(() => onError("upload failed: network error"));

    expect(screen.getByRole("alert")).toHaveTextContent("upload failed: network error");
  });

  it("attaches the files that are chosen, at the cursor", async () => {
    render(
      <MarkdownEditor
        vault={MAIN_VAULT}
        value=""
        onChange={vi.fn()}
        currentPath="notes/a.md"
      />,
    );
    const view = { name: "the editor" };
    capturedProps.onCreateEditor(view);
    const file = new File(["%PDF-"], "report.pdf", { type: "application/pdf" });
    await userEvent.upload(screen.getByLabelText("Files to attach"), file);
    expect(mockAttach).toHaveBeenCalledWith(view, [file]);
  });
});
