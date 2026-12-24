import type { VaultPolicy } from "../types/auth";

/** `GET /api/vaults/{vault}/policy` for a vault nothing locks, with no
 * default and no review period of its own. */
export function makeVaultPolicy(overrides: Partial<VaultPolicy> = {}): VaultPolicy {
  return {
    access_without_rule: null,
    review_period_days: null,
    locked: false,
    env_var: null,
    shadowed: null,
    ...overrides,
  };
}
