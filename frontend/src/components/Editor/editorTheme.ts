import { HighlightStyle, syntaxHighlighting } from "@codemirror/language";
import type { Extension } from "@codemirror/state";
import { EditorView } from "@codemirror/view";
import { tags } from "@lezer/highlight";
import type { ThemeMode } from "../../lib/themes";

// The colours are the page's own tokens (index.css), so the editor has the look
// of every theme without knowing any of them.
const LOOK = {
  "&": { backgroundColor: "var(--bg)", color: "var(--text)" },
  "&.cm-focused": { outline: "2px solid var(--accent)", outlineOffset: "-2px" },
  ".cm-content": { caretColor: "var(--text)", padding: "0.75rem 0" },
  ".cm-line": { padding: "0 0.75rem" },
  "&.cm-focused .cm-cursor, .cm-dropCursor": { borderLeftColor: "var(--text)" },
  "&.cm-focused > .cm-scroller > .cm-selectionLayer .cm-selectionBackground, .cm-selectionBackground, .cm-content ::selection":
    { backgroundColor: "color-mix(in srgb, var(--accent) 30%, transparent)" },
  ".cm-gutters": {
    backgroundColor: "var(--bg)",
    color: "var(--text-faint)",
    borderRight: "none",
  },
  ".cm-activeLine": {
    backgroundColor: "color-mix(in srgb, var(--accent) 6%, transparent)",
  },
  ".cm-activeLineGutter": { backgroundColor: "transparent", color: "var(--text)" },
  "&.cm-focused .cm-matchingBracket": {
    backgroundColor: "var(--bg-subtle)",
    color: "var(--text)",
  },
  ".cm-searchMatch": {
    backgroundColor: "var(--highlight-bg)",
    outline: "1px solid var(--accent)",
  },
  ".cm-searchMatch-selected": {
    backgroundColor: "color-mix(in srgb, var(--accent) 45%, transparent)",
  },
  ".cm-selectionMatch": { backgroundColor: "var(--highlight-bg)" },
  ".cm-panels, .cm-tooltip": {
    backgroundColor: "var(--bg-sidebar)",
    color: "var(--text)",
    borderColor: "var(--border)",
  },
  ".cm-button": {
    backgroundImage: "none",
    backgroundColor: "var(--bg)",
    borderColor: "var(--border)",
  },
  ".cm-textfield": {
    backgroundColor: "var(--bg)",
    borderColor: "var(--border-strong)",
  },
  ".cm-tooltip-autocomplete ul li[aria-selected]": {
    backgroundColor: "var(--accent)",
    color: "var(--accent-fg)",
  },
} as const;

// Weight and slant tell the parts of a text apart, not colours: few would be
// readable in all of the themes.
const TEXT = HighlightStyle.define([
  { tag: tags.heading, fontWeight: "700" },
  { tag: tags.strong, fontWeight: "700" },
  { tag: tags.emphasis, fontStyle: "italic" },
  { tag: tags.strikethrough, textDecoration: "line-through" },
  {
    tag: [tags.link, tags.keyword, tags.typeName, tags.tagName],
    color: "var(--accent)",
  },
  {
    tag: [tags.meta, tags.url, tags.quote, tags.comment, tags.string],
    color: "var(--text-muted)",
  },
]);

/** How the editor looks; `mode` is for the parts CodeMirror styles itself. */
export function editorTheme(mode: ThemeMode): Extension {
  return [
    EditorView.theme(LOOK, { dark: mode === "dark" }),
    syntaxHighlighting(TEXT),
    // Notes are prose: a long line goes on below, not out of sight.
    EditorView.lineWrapping,
    EditorView.contentAttributes.of({ "aria-label": "Text of the note" }),
  ];
}
