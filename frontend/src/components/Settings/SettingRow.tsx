import { type ReactNode, useId } from "react";
import type { SettingField } from "../../types/settings";

/** What a control needs to be named and described by its row. */
export interface RowAria {
  "aria-labelledby": string;
  "aria-describedby"?: string;
}

/** One row of a settings list: the name, the value or its control, and a
 * line of notes under it. The value or control is named by the label and
 * described by the notes, so a screen reader reads "Set on the server by
 * ..." with the value it explains. */
export function SettingRowShell({
  label,
  value,
  control,
  note,
  actions,
  error,
}: {
  label: string;
  /** A read-only value, shown where the control would be. */
  value?: string;
  control?: (aria: RowAria) => ReactNode;
  note?: ReactNode;
  actions?: ReactNode;
  error?: string | null;
}) {
  const nameId = useId();
  const noteId = useId();
  const aria: RowAria = {
    "aria-labelledby": nameId,
    "aria-describedby": note ? noteId : undefined,
  };
  return (
    <li className="settings-list-item">
      <div className="settings-list-item-main">
        <span id={nameId} className="settings-list-item-name">
          {label}
        </span>
      </div>
      {control ? (
        control(aria)
      ) : (
        // A fieldset would add a border and a legend; the group only ties the
        // value to its label and notes.
        // biome-ignore lint/a11y/useSemanticElements: see above
        <span className="settings-row-value" role="group" {...aria}>
          {value}
        </span>
      )}
      {actions}
      {note && (
        <div id={noteId} className="settings-list-item-meta">
          {note}
        </div>
      )}
      {error && (
        <p className="error-text settings-row-error" role="alert">
          {error}
        </p>
      )}
    </li>
  );
}

/** What a Reset of `field` does, from where the field lands without its
 * saved value: "Reset to default" or "Reset to the main vault's setting". */
export function resetAction(
  field: Pick<SettingField<unknown>, "fallback_source">,
): string {
  return field.fallback_source === "inherited"
    ? "Reset to the main vault's setting"
    : "Reset to default";
}

/** One settings field with where its value came from (R3). Editable, it
 * shows `control`, with a Reset button while the app holds a saved value
 * and "Follows the main vault's server setting" when that is where it comes
 * from. Locked by a server variable, it shows the value read-only with
 * "Set on the server by <variable>", and the value saved in the app (which
 * applies if the variable is removed) with a Clear button. */
export function SettingRow<T>({
  label,
  field,
  display,
  control,
  help,
  resetDisplay = display,
  disabled,
  onReset,
}: {
  label: string;
  field: SettingField<T>;
  /** How a value of this field reads. */
  display: (value: T) => string;
  control: (aria: RowAria) => ReactNode;
  /** Plain advice about the field, under it while editable. */
  help?: ReactNode;
  /** How the value a Reset goes back to reads in the Reset button, when
   * `display` is too long for it. */
  resetDisplay?: (value: T) => string;
  disabled: boolean;
  /** Clears the value saved in the app (a Reset, or a Clear under a lock). */
  onReset: () => void;
}) {
  const variable = field.env_var && <code>{field.env_var}</code>;
  const resetLabel = `${resetAction(field)} (${resetDisplay(field.fallback_value)})`;
  let note: ReactNode = help;
  let actions: ReactNode = null;
  if (field.locked) {
    note = (
      <span>
        Set on the server by {variable}.
        {field.shadowed !== null && (
          <>
            {" "}
            Your saved value ({display(field.shadowed)}) applies if {variable} is
            removed.
          </>
        )}
      </span>
    );
    if (field.shadowed !== null) {
      actions = (
        <button
          type="button"
          className="btn btn-sm btn-after-value"
          aria-label={`Clear: ${label}`}
          disabled={disabled}
          onClick={onReset}
        >
          Clear
        </button>
      );
    }
  } else {
    if (field.source === "inherited") {
      note = (
        <>
          <span>Follows the main vault's server setting.</span> {help}
        </>
      );
    }
    if (field.source === "stored") {
      actions = (
        <button
          type="button"
          className="btn btn-sm btn-after-value"
          aria-label={`${resetLabel}: ${label}`}
          disabled={disabled}
          onClick={onReset}
        >
          {resetLabel}
        </button>
      );
    }
  }
  return (
    <SettingRowShell
      label={label}
      value={field.locked ? display(field.value) : undefined}
      control={field.locked ? undefined : control}
      note={note}
      actions={actions}
    />
  );
}
