import { openSearchPanel } from "@codemirror/search";
import { EditorView } from "@codemirror/view";
import { act, render } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import { MAIN_VAULT } from "../../lib/vaultRef";
import type { NoteMeta } from "../../types/note";

// With the real CodeMirror, unlike MarkdownEditor.test.tsx: only it can show
// that a new render leaves the find panel open.
let notes: NoteMeta[] = [];
let theme = "light";
vi.mock("../../context/NotesContext", () => ({ useNotes: () => ({ notes }) }));
vi.mock("../../context/ThemeContext", () => ({ useTheme: () => ({ theme }) }));

import { MarkdownEditor } from "./MarkdownEditor";

it("keeps the find panel open when the text, the notes or the theme change", () => {
  const editor = (value: string) => (
    <MarkdownEditor
      vault={MAIN_VAULT}
      value={value}
      onChange={() => {}}
      currentPath="a.md"
    />
  );
  const { container, rerender } = render(editor("one"));
  const view = EditorView.findFromDOM(
    container.querySelector(".cm-editor") as HTMLElement,
  );
  act(() => {
    openSearchPanel(view as EditorView);
  });
  const panel = () => container.querySelector(".cm-search");
  expect(panel()).not.toBeNull();

  rerender(editor("two"));
  expect(panel()).not.toBeNull();
  notes = [];
  theme = "dark";
  rerender(editor("two"));
  expect(panel()).not.toBeNull();
});
