/** The colour themes a person can pick. The colours themselves live in
 * `index.css` (one `:root[data-theme="<id>"]` block each); `preview` only
 * repeats three of them to draw a swatch and to colour the phone's status
 * bar, and a test checks the two stay in step. */
export type ThemeMode = "light" | "dark";

export interface ThemeDefinition {
  id: string;
  label: string;
  /** What the editor, diagrams and graph ask for: they only know light and
   * dark. */
  mode: ThemeMode;
  description: string;
  preview: { bg: string; text: string; accent: string };
}

export const THEMES: readonly ThemeDefinition[] = [
  {
    id: "light",
    label: "Parchment",
    mode: "light",
    description: "Warm cream and amber, the default light theme.",
    preview: { bg: "#f4ede0", text: "#1f1b16", accent: "#8a5a1e" },
  },
  {
    id: "paper",
    label: "Paper",
    mode: "light",
    description: "Neutral white with a blue accent.",
    preview: { bg: "#fafaf7", text: "#1a1a1a", accent: "#1f5fae" },
  },
  {
    id: "hc-light",
    label: "High contrast",
    mode: "light",
    description: "Black on white with strong borders, for easier reading.",
    preview: { bg: "#ffffff", text: "#000000", accent: "#0033a0" },
  },
  {
    id: "dark",
    label: "Ember",
    mode: "dark",
    description: "Warm charcoal and amber, the default dark theme.",
    preview: { bg: "#26221d", text: "#ece4d3", accent: "#d9a54a" },
  },
  {
    id: "midnight",
    label: "Midnight",
    mode: "dark",
    description: "Cool slate with a soft blue accent.",
    preview: { bg: "#141a24", text: "#e6ebf5", accent: "#8fb4ff" },
  },
  {
    id: "hc-dark",
    label: "High contrast",
    mode: "dark",
    description: "White on black with strong borders, for easier reading.",
    preview: { bg: "#000000", text: "#ffffff", accent: "#ffd24a" },
  },
];

export const DEFAULT_THEME: Record<ThemeMode, string> = {
  light: "light",
  dark: "dark",
};

export function findTheme(id: string | null | undefined): ThemeDefinition | undefined {
  return THEMES.find((theme) => theme.id === id);
}
