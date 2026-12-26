import { describeDue } from "../../lib/due";

/** When a task is due, standing out once that is past. */
export function DueLabel({ due, isDone }: { due: string; isDone: boolean }) {
  const { text, isLate } = describeDue(due, isDone);
  return <span className={isLate ? "fact is-late" : "fact"}>{text}</span>;
}
