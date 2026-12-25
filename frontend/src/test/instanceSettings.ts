import type { InstanceSettings } from "../types/auth";

/** `GET /api/instance-settings` for an install that sets nothing in the
 * environment: every editable field at its default, none locked. */
export function makeInstanceSettings(
  overrides: Partial<InstanceSettings> = {},
): InstanceSettings {
  return {
    main_vault_access: "write",
    main_vault_access_env_var: null,
    main_vault_access_fallback: "write",
    admins_use_every_vault: true,
    activity_log: false,
    activity_retention_days: null,
    fields: {
      activity_log: {
        value: false,
        source: "default",
        env_var: null,
        locked: false,
        shadowed: null,
        fallback_value: false,
        fallback_source: "default",
      },
      activity_retention_days: {
        value: 0,
        source: "default",
        env_var: null,
        locked: false,
        shadowed: null,
        fallback_value: 0,
        fallback_source: "default",
      },
      token_max_days: {
        value: 0,
        source: "default",
        env_var: null,
        locked: false,
        shadowed: null,
        fallback_value: 0,
        fallback_source: "default",
      },
      timezone: {
        value: "server",
        source: "default",
        env_var: null,
        locked: false,
        shadowed: null,
        fallback_value: "server",
        fallback_source: "default",
      },
    },
    server_timezone: "UTC",
    vaults_dir: "",
    vaults_dir_not_mounted: false,
    ...overrides,
  };
}
