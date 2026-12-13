import { type KeyboardEvent, type ReactNode, useEffect, useRef } from "react";

export type SettingsTab = { id: string; label: string };

const panelId = (id: string) => `settings-panel-${id}`;
const tabId = (id: string) => `settings-tab-${id}`;

/** The tab row at the top of Settings: Account, Access, Preferences, Vaults, Server.
 * One tab stops in the Tab order (the selected one); the arrow keys, Home
 * and End move between them. The caller owns which one is selected. */
export function SettingsTabList({
  tabs,
  active,
  onSelect,
}: {
  tabs: SettingsTab[];
  active: string;
  onSelect: (id: string) => void;
}) {
  const refs = useRef<Record<string, HTMLButtonElement | null>>({});

  // The row scrolls sideways on a narrow screen: keep the selected tab in
  // view, also when a link such as `#server` opened it. jsdom has no
  // `scrollIntoView`.
  useEffect(() => {
    refs.current[active]?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
  }, [active]);

  function handleKey(event: KeyboardEvent, index: number) {
    const last = tabs.length - 1;
    const target =
      event.key === "ArrowRight"
        ? (index + 1) % tabs.length
        : event.key === "ArrowLeft"
          ? (index - 1 + tabs.length) % tabs.length
          : event.key === "Home"
            ? 0
            : event.key === "End"
              ? last
              : null;
    if (target === null) return;
    event.preventDefault();
    const next = tabs[target];
    onSelect(next.id);
    refs.current[next.id]?.focus();
  }

  return (
    <div className="settings-tabs" role="tablist" aria-label="Settings sections">
      {tabs.map((tab, index) => (
        <button
          key={tab.id}
          ref={(node) => {
            refs.current[tab.id] = node;
          }}
          type="button"
          role="tab"
          id={tabId(tab.id)}
          aria-selected={tab.id === active}
          aria-controls={panelId(tab.id)}
          tabIndex={tab.id === active ? 0 : -1}
          className="settings-tab"
          onClick={() => onSelect(tab.id)}
          onKeyDown={(event) => handleKey(event, index)}
        >
          {tab.label}
        </button>
      ))}
    </div>
  );
}

/** One tab's content. Every panel stays mounted and the inactive ones are
 * only hidden, so switching tabs never loses what a section holds (an open
 * dialog, a one-time token, a half-typed form) or loads it twice. */
export function SettingsTabPanel({
  id,
  active,
  children,
}: {
  id: string;
  active: boolean;
  children: ReactNode;
}) {
  return (
    <div
      role="tabpanel"
      id={panelId(id)}
      aria-labelledby={tabId(id)}
      hidden={!active}
      className="settings-panel"
    >
      {children}
    </div>
  );
}
