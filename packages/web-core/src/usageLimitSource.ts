import type {
  AccountProfile,
  SessionPresetSpec,
  UsageLimitSource,
  UsageProviderAccountOption,
  UsageProviderOption,
  UsageSourceFields,
} from "./types";

export interface UsageLimitSourceValue {
  source: UsageLimitSource;
  providerId: string | null;
  accountKey: string | null;
}

export const PLUGIN_SELECTION: UsageLimitSourceValue = {
  source: "plugin",
  providerId: null,
  accountKey: null,
};

// Reads a session record or a preset spec.
export function selectionFromRecord(
  record: Pick<SessionPresetSpec, "usage_limit_source" | "usage_provider_id" | "usage_provider_account_key">,
): UsageLimitSourceValue {
  if (record.usage_limit_source === "usage_provider") {
    return {
      source: "usage_provider",
      providerId: record.usage_provider_id ?? null,
      accountKey: record.usage_provider_account_key ?? null,
    };
  }
  return PLUGIN_SELECTION;
}

export function usageSourceFields(selection: UsageLimitSourceValue): Required<UsageSourceFields> {
  return {
    usage_limit_source: selection.source,
    usage_provider_id: selection.providerId,
    usage_provider_account_key: selection.accountKey,
  };
}

export function sameSelection(
  a: UsageLimitSourceValue,
  b: UsageLimitSourceValue,
): boolean {
  return (
    a.source === b.source &&
    a.providerId === b.providerId &&
    a.accountKey === b.accountKey
  );
}

// The source a new session on the profile starts on: its usage provider's one account. Null while the
// profile names no provider, or that provider is off or does not report exactly one account.
export function profileUsageDefault(
  profile: AccountProfile | null | undefined,
  options: UsageProviderOption[],
): UsageLimitSourceValue | null {
  const provider = options.find((option) => option.id === profile?.usage_provider);
  if (!provider || provider.accounts.length !== 1) return null;
  return { source: "usage_provider", providerId: provider.id, accountKey: provider.accounts[0].account_key };
}

// The source a session ends on when its profile changes from `from` to `to` and none is picked: the
// new profile's default, else the agent's own readout if the session is still on the old one's, else
// its own. The server applies the same rule.
export function usageAfterProfileSwitch(
  current: UsageLimitSourceValue,
  from: AccountProfile | null | undefined,
  to: AccountProfile | null | undefined,
  options: UsageProviderOption[],
): UsageLimitSourceValue {
  const next = profileUsageDefault(to, options);
  if (next) return next;
  const left = from?.usage_provider;
  if (!left || current.source !== "usage_provider" || current.providerId !== left) return current;
  // With several accounts no default applies, so one of them was picked.
  const accounts = options.find((option) => option.id === left)?.accounts.length ?? 0;
  return accounts > 1 ? current : PLUGIN_SELECTION;
}

const USAGE_PLUGIN_LABEL = "Agent plugin";
const UNAVAILABLE_CHOICE = "__unavailable__";

export interface UsageSourceChoice {
  value: string;
  label: string;
  disabled?: boolean;
}

export interface UsageSourceChoices {
  value: string;
  choices: UsageSourceChoice[];
  // The selected provider's accounts, when it has more than one to choose from.
  accounts: UsageProviderAccountOption[];
}

// "Provider — account", or just the provider when the labels match.
export function usageSourceLabel(providerLabel: string, accountLabel: string): string {
  return providerLabel === accountLabel ? providerLabel : `${providerLabel} — ${accountLabel}`;
}

// The "usage limits from" choices: the agent plugin, then each provider. A
// provider with one account names it; one with none cannot be picked. A saved
// provider or account no longer published stays shown, disabled, until replaced.
export function usageSourceChoices(options: UsageProviderOption[], value: UsageLimitSourceValue): UsageSourceChoices {
  const provider =
    value.source === "usage_provider" && value.providerId
      ? (options.find((option) => option.id === value.providerId) ?? null)
      : null;
  const accountExists = provider?.accounts.some((account) => account.account_key === value.accountKey) ?? false;
  const unavailable = value.source === "usage_provider" && !accountExists;
  const choices: UsageSourceChoice[] = [
    { value: "plugin", label: USAGE_PLUGIN_LABEL },
    ...options.map((option) => ({
      value: `provider:${option.id}`,
      label:
        option.accounts.length === 0
          ? `${option.label} (unavailable)`
          : option.accounts.length === 1
            ? usageSourceLabel(option.label, option.accounts[0].account_label)
            : option.label,
      disabled: option.accounts.length === 0,
    })),
  ];
  if (unavailable) {
    choices.push({
      value: UNAVAILABLE_CHOICE,
      label: value.providerId ? `Unavailable: ${value.providerId} account` : "Unavailable account",
      disabled: true,
    });
  }
  return {
    value: unavailable ? UNAVAILABLE_CHOICE : provider ? `provider:${provider.id}` : "plugin",
    choices,
    accounts: provider && provider.accounts.length > 1 ? provider.accounts : [],
  };
}

// The selection for a picked choice, or null when it cannot be picked. A
// provider starts on its first account.
export function selectUsageSource(options: UsageProviderOption[], choice: string): UsageLimitSourceValue | null {
  if (choice === "plugin") return PLUGIN_SELECTION;
  if (!choice.startsWith("provider:")) return null;
  const id = choice.slice("provider:".length);
  const provider = options.find((option) => option.id === id);
  if (!provider || provider.accounts.length === 0) return null;
  return { source: "usage_provider", providerId: id, accountKey: provider.accounts[0].account_key };
}
