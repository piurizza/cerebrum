import type { Board } from "../types/note";

/** The path of a new card's note: in `tasks/`, named after its title without
 * what a file name can't have everywhere. `.md` alone when nothing is left. */
export function cardFileName(title: string): string {
  let name = title
    // biome-ignore lint/suspicious/noControlCharactersInRegex: file names can't have them
    .replace(/[\\/:*?"<>|#^[\]\u0000-\u001f\u007f]+/g, " ")
    .replace(/\s+/g, " ");
  // A file name holds 255 bytes, and a letter can take four of them.
  const bytes = new TextEncoder();
  while (bytes.encode(name).length > 200) name = [...name].slice(0, -1).join("");
  name = name.replace(/^[. ]+|[. ]+$/g, "");
  // Names that Windows keeps for devices, also with something after a dot.
  if (/^(con|prn|aux|nul|com\d|lpt\d)(\.|$)/i.test(name)) name = `Task ${name}`;
  return name === "" ? ".md" : `tasks/${name}.md`;
}

/** A property's name as the server compares it. */
function propertyKey(key: string): string {
  return key.trim().split(/\s+/).join("-").toLowerCase().normalize("NFC");
}

/** The text of a new card's note, with what the board looks for. Quoted, so
 * that YAML reads each value as the text it is. */
export function newCardText(
  title: string,
  board: Pick<Board, "card_properties" | "card_tags" | "group_by">,
  column: string | null,
): string {
  const lines = Object.entries({ title, ...board.card_properties }).map(
    ([key, value]) => `${key}: ${JSON.stringify(value)}`,
  );
  if (column !== null && !(propertyKey(board.group_by) in board.card_properties)) {
    lines.push(`${board.group_by}: ${JSON.stringify(column)}`);
  }
  if (board.card_tags.length > 0) {
    lines.push(`tags: ${JSON.stringify(board.card_tags)}`);
  }
  return `---\n${lines.join("\n")}\n---\n`;
}
