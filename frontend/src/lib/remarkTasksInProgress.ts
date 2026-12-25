import type { MdNode } from "./remarkWikilinks";

/** The property such an item's `<li>` has, as a hast property name. */
export const TASK_IN_PROGRESS = "dataTaskInProgress";

/** Remark plugin: `- [/] text`, a task in progress, becomes an open task like
 * GFM's `- [ ] text`, marked with `TASK_IN_PROGRESS`. GFM leaves it as text. */
export function remarkTasksInProgress() {
  return visit;
}

function visit(node: MdNode & { checked?: boolean | null }): void {
  const text = node.type === "listItem" ? node.children?.[0]?.children?.[0] : undefined;
  const written =
    text?.type === "text" ? /^\[\/\][ \t]+(?=\S)/.exec(text.value ?? "") : null;
  if (text && written && node.children?.[0].type === "paragraph") {
    text.value = text.value?.slice(written[0].length);
    node.checked = false;
    node.data = { ...node.data, hProperties: { [TASK_IN_PROGRESS]: "true" } };
  }
  for (const child of node.children ?? []) visit(child);
}
