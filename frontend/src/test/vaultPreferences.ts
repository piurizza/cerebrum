import type { SettingField, VaultPreferences } from "../types/settings";

/** One settings field the server set to its default: not locked, no variable,
 * and its own fallback. */
export function makeSettingField<T>(
  value: T,
  overrides: Partial<SettingField<T>> = {},
): SettingField<T> {
  return {
    value,
    source: "default",
    env_var: null,
    locked: false,
    shadowed: null,
    fallback_value: value,
    fallback_source: "default",
    ...overrides,
  };
}

/** `GET /api/vaults/{vault}/preferences` for a vault nothing locks: every
 * field at its default, no home note. */
export function makeVaultPreferences(
  overrides: Partial<VaultPreferences> = {},
): VaultPreferences {
  return {
    daily_note_folder: makeSettingField("daily"),
    templates_folder: makeSettingField("templates"),
    link_format: makeSettingField<"markdown" | "wikilink">("markdown"),
    home_note: makeSettingField(""),
    daily_heading: makeSettingField(""),
    ...overrides,
  };
}
