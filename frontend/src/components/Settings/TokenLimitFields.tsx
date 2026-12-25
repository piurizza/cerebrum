import { useId } from "react";
import type { TokenLimits } from "../../api/client";

/** What the fields below hold while a token is being set up. */
export interface TokenLimitDraft {
  /** Days, as typed; empty is no end. */
  days: string;
  /** The names of the ticked vaults; none is every vault. */
  vaults: string[];
}

export const NO_LIMITS: TokenLimitDraft = { days: "", vaults: [] };

export function limitsOf(draft: TokenLimitDraft): TokenLimits {
  return {
    expires_in_days: draft.days === "" ? null : Number(draft.days),
    vaults: draft.vaults.length === 0 ? null : draft.vaults,
  };
}

/** The end date of a new token, and with more than one name in `vaults` the
 * vaults it is for. `owner` tells the field apart where several accounts' forms
 * are on one page. */
export function TokenLimitFields({
  value,
  onChange,
  vaults = [],
  owner,
}: {
  value: TokenLimitDraft;
  onChange: (value: TokenLimitDraft) => void;
  vaults?: string[];
  owner?: string;
}) {
  const hintId = useId();
  return (
    <>
      <label className="rename-field">
        Ends after (days)
        <input
          type="number"
          min={1}
          max={36500}
          step={1}
          placeholder="never"
          aria-label={
            owner === undefined ? undefined : `Ends after (days) for ${owner}`
          }
          value={value.days}
          onChange={(event) => onChange({ ...value, days: event.target.value })}
        />
      </label>
      {vaults.length > 1 && (
        <fieldset className="token-vaults" aria-describedby={hintId}>
          <legend>Only for these vaults</legend>
          {vaults.map((name) => (
            <label key={name} className="settings-checkbox">
              <input
                type="checkbox"
                checked={value.vaults.includes(name)}
                onChange={(event) =>
                  onChange({
                    ...value,
                    vaults: event.target.checked
                      ? [...value.vaults, name]
                      : value.vaults.filter((other) => other !== name),
                  })
                }
              />
              {name}
            </label>
          ))}
          <span id={hintId} className="empty-hint">
            With none ticked, the token reaches every vault you can use, now and later.
          </span>
        </fieldset>
      )}
    </>
  );
}
