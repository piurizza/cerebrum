import { type KeyboardEvent, useEffect, useId, useRef, useState } from "react";
import { Icon } from "../Icon";

export interface MenuAction {
  label: string;
  onSelect: () => void;
  isDisabled?: boolean;
  /** Why it can't be chosen now, or what it does. */
  hint?: string;
  isDanger?: boolean;
}

/** A "⋯" button with a menu of the less used actions, as the ARIA menu button
 * pattern has it: arrows, Home and End move, Escape and Tab close. An action
 * that can't be used now stays in the list, where its hint says why. */
export function ActionMenu({
  label,
  actions,
}: {
  label: string;
  actions: MenuAction[];
}) {
  const [isOpen, setIsOpen] = useState(false);
  const id = useId();
  const rootRef = useRef<HTMLDivElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const listRef = useRef<HTMLDivElement>(null);

  function items(): HTMLButtonElement[] {
    return [...(listRef.current?.querySelectorAll("button") ?? [])];
  }

  function close() {
    setIsOpen(false);
    buttonRef.current?.focus();
  }

  useEffect(() => {
    if (!isOpen) return;
    listRef.current?.querySelector("button")?.focus();
    function handlePointer(event: PointerEvent) {
      if (!rootRef.current?.contains(event.target as Node)) setIsOpen(false);
    }
    document.addEventListener("pointerdown", handlePointer);
    return () => document.removeEventListener("pointerdown", handlePointer);
  }, [isOpen]);

  function handleKeyDown(event: KeyboardEvent) {
    if (event.key === "Tab") {
      setIsOpen(false);
      return;
    }
    if (event.key === "Escape") {
      event.stopPropagation();
      close();
      return;
    }
    const all = items();
    const now = all.indexOf(document.activeElement as HTMLButtonElement);
    const next = {
      ArrowDown: (now + 1) % all.length,
      ArrowUp: (now - 1 + all.length) % all.length,
      Home: 0,
      End: all.length - 1,
    }[event.key];
    if (next === undefined) return;
    event.preventDefault();
    all[next]?.focus();
  }

  return (
    <div className="action-menu" ref={rootRef}>
      <button
        type="button"
        ref={buttonRef}
        className="btn btn-sm btn-icon"
        aria-label={label}
        title={label}
        aria-haspopup="menu"
        aria-expanded={isOpen}
        aria-controls={isOpen ? id : undefined}
        onClick={() => setIsOpen((open) => !open)}
      >
        <Icon name="more" />
      </button>
      {isOpen && (
        <div
          id={id}
          ref={listRef}
          role="menu"
          tabIndex={-1}
          aria-label={label}
          className="action-menu-list"
          onKeyDown={handleKeyDown}
        >
          {actions.map((action) => (
            <button
              key={action.label}
              type="button"
              role="menuitem"
              tabIndex={-1}
              className={action.isDanger ? "is-danger" : undefined}
              aria-disabled={action.isDisabled || undefined}
              onClick={() => {
                if (action.isDisabled) return;
                // Back to the button first: what the action opens takes the
                // focus from there, and gives it back.
                close();
                action.onSelect();
              }}
            >
              {action.label}
              {action.hint && <span className="action-menu-hint">{action.hint}</span>}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
