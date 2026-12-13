import type { InstanceSettings } from "../types/auth";

/** `GET /api/instance-settings` for an install that sets nothing in the
 * environment: every editable field at its default, none locked. */
export function makeInstanceSettings(
  overrides: Partial<InstanceSettings> = {},
): InstanceSettings {
  return {
    main_vault_access: "write",
    activity_log: false,
    activity_retention_days: null,
    fields: {
      activity_log: {
        value: false,
        source: "default",
        env_var: null,
        locked: false,
        shadowed: null,
      },
      activity_retention_days: {
        value: 0,
        source: "default",
        env_var: null,
        locked: false,
        shadowed: null,
      },
      timezone: {
        value: "server",
        source: "default",
        env_var: null,
        locked: false,
        shadowed: null,
      },
    },
    vaults_dir: "",
    vaults_dir_not_mounted: false,
    ...overrides,
  };
}
