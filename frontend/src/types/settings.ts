// Re-exports of generated OpenAPI schema types for the settings the app
// edits (see types/auth.ts for the pattern and why the `_Pin*` types
// exist). Do not hand-edit; edit the backend model and regenerate instead.
import type { components } from "../api/generated/schema";
import type { EqualKeys, Expect } from "./pinSchema";

/** Where a field's value comes from: `env` (a variable on the server; the
 * field is locked), `stored` (saved in the app), `inherited` (the main
 * vault's server setting, for another vault) or `default`. */
export type SettingSource = components["schemas"]["BoolSetting"]["source"];

/** What every settings field reports besides its value. `env_var` names the
 * variable behind `env`, or behind `inherited` (the main vault's). When a
 * variable locks the field, `shadowed` is the value saved in the app, which
 * applies if the variable is removed. */
export interface SettingField<T> {
  value: T;
  source: SettingSource;
  env_var: string | null;
  locked: boolean;
  shadowed: T | null;
}

export type BoolSetting = components["schemas"]["BoolSetting"];
export type IntSetting = components["schemas"]["IntSetting"];
export type StringSetting = components["schemas"]["StringSetting"];
export type LinkFormatSetting = components["schemas"]["LinkFormatSetting"];
export type _PinSettingFields = [
  Expect<
    EqualKeys<BoolSetting, "source" | "env_var" | "locked" | "value" | "shadowed">
  >,
  Expect<EqualKeys<IntSetting, "source" | "env_var" | "locked" | "value" | "shadowed">>,
  Expect<
    EqualKeys<StringSetting, "source" | "env_var" | "locked" | "value" | "shadowed">
  >,
  Expect<
    EqualKeys<LinkFormatSetting, "source" | "env_var" | "locked" | "value" | "shadowed">
  >,
];

export type InstanceSettingsUpdate = components["schemas"]["InstanceSettingsUpdate"];
export type _PinInstanceSettingsUpdate = Expect<
  EqualKeys<
    InstanceSettingsUpdate,
    "activity_log" | "activity_retention_days" | "timezone"
  >
>;

/** The note preferences of one vault, each with where it came from. */
export type VaultPreferences = components["schemas"]["VaultPreferencesView"];
export type _PinVaultPreferences = Expect<
  EqualKeys<
    VaultPreferences,
    "daily_note_folder" | "templates_folder" | "link_format" | "home_note"
  >
>;

export type VaultPreferencesUpdate = components["schemas"]["VaultPreferencesUpdate"];
export type _PinVaultPreferencesUpdate = Expect<
  EqualKeys<
    VaultPreferencesUpdate,
    "daily_note_folder" | "templates_folder" | "link_format" | "home_note"
  >
>;
