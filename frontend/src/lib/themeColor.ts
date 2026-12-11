import { DEFAULT_THEME, findTheme } from "./themes";

/**
 * Point every `<meta name="theme-color">` at the colour of the theme `id`
 * (its background), so the phone's status bar matches it.
 *
 * `index.html` ships three such tags: a media-less one plus a
 * `prefers-color-scheme` light/dark pair. A given browser honours whichever
 * currently matches, and that isn't knowable here -- so the in-app choice
 * (R11) has to win by overwriting *all* of them, media-qualified or not.
 * A no-op (never throws) when the document carries none.
 */
export function setThemeColor(id: string): void {
  const color = (findTheme(id) ?? findTheme(DEFAULT_THEME.light))?.preview.bg;
  if (!color) return;
  const tags = document.querySelectorAll<HTMLMetaElement>('meta[name="theme-color"]');
  for (const tag of tags) {
    tag.content = color;
  }
}
