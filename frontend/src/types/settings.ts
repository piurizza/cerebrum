// Re-exports of generated OpenAPI schema types for the settings the app
// edits (see types/auth.ts for the pattern and why the `_Pin*` types
// exist). Do not hand-edit; edit the backend model and regenerate instead.
import type { components } from "../api/generated/schema";
import type { EqualKeys, Expect } from "./pinSchema";

/** Where a field's value comes from: `env` (a variable on the server; the
 * field is locked), `stored` (saved in the app), `inherited` (the main
 * vault's server setting, for another vault) or `default`. */
export type SettingSource = components["schemas"]["BoolSetting"]["source"];

/** Where a field lands when its saved value is cleared: `env` (a variable
 * locks it), `inherited` (the main vault's server setting) or `default`. */
export type FallbackSource = components["schemas"]["BoolSetting"]["fallback_source"];

/** What every settings field reports besides its value. `env_var` names the
 * variable behind `env`, or behind `inherited` (the main vault's). When a
 * variable locks the field, `shadowed` is the value saved in the app, which
 * applies if the variable is removed. `fallback_value` and `fallback_source`
 * are what a Reset goes back to. */
export interface SettingField<T> {
  value: T;
  source: SettingSource;
  env_var: string | null;
  locked: boolean;
  shadowed: T | null;
  fallback_value: T;
  fallback_source: FallbackSource;
}

export type BoolSetting = components["schemas"]["BoolSetting"];
export type IntSetting = components["schemas"]["IntSetting"];
export type StringSetting = components["schemas"]["StringSetting"];
export type LinkFormatSetting = components["schemas"]["LinkFormatSetting"];
type FieldKeys =
  | "source"
  | "env_var"
  | "locked"
  | "value"
  | "shadowed"
  | "fallback_value"
  | "fallback_source";
export type _PinSettingFields = [
  Expect<EqualKeys<BoolSetting, FieldKeys>>,
  Expect<EqualKeys<IntSetting, FieldKeys>>,
  Expect<EqualKeys<StringSetting, FieldKeys>>,
  Expect<EqualKeys<LinkFormatSetting, FieldKeys>>,
];

export type InstanceSettingsUpdate = components["schemas"]["InstanceSettingsUpdate"];
export type _PinInstanceSettingsUpdate = Expect<
  EqualKeys<
    InstanceSettingsUpdate,
    "token_max_days" | "activity_log" | "activity_retention_days" | "timezone"
  >
>;

/** The note preferences of one vault, each with where it came from. */
export type VaultPreferences = components["schemas"]["VaultPreferencesView"];
export type _PinVaultPreferences = Expect<
  EqualKeys<
    VaultPreferences,
    | "daily_note_folder"
    | "templates_folder"
    | "link_format"
    | "home_note"
    | "daily_heading"
  >
>;

export type VaultPreferencesUpdate = components["schemas"]["VaultPreferencesUpdate"];
export type _PinVaultPreferencesUpdate = Expect<
  EqualKeys<
    VaultPreferencesUpdate,
    | "daily_note_folder"
    | "templates_folder"
    | "link_format"
    | "home_note"
    | "daily_heading"
  >
>;
