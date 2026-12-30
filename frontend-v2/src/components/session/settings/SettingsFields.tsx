"use client";

import { permissionModesFor, transportLabel, type BackendCatalog } from "@waypoint/web-core/backends";
import type { SessionSettingsController } from "@waypoint/web-core/hooks/useSessionSettings";
import { defaultModelChoiceLabel, effortChoices, modelChoices } from "@waypoint/web-core/launch/models";
import { effortLabel } from "@waypoint/web-core/modelDisplay";
import { modelFallback } from "@waypoint/web-core/session/modelFallback";
import { settingsFieldGates } from "@waypoint/web-core/session/settingsFields";
import type { AssistantSettingsSource, SessionRecord } from "@waypoint/web-core/types";
import { selectUsageSource, usageSourceChoices } from "@waypoint/web-core/usageLimitSource";

import { ARGS_FORMAT, CONFIG_FORMAT, Disclosure, LinesField } from "@/components/launch/AdvancedFields";
import { RunningModel } from "@/components/session/RunningModel";
import { ChoiceRow, type ChoiceOption } from "@/components/ui/Choice";
import { SettingsSection } from "@/components/ui/Settings";
import { TitleField } from "@/components/ui/TitleField";

import { AssistantFields } from "./AssistantFields";
import { SettingsEnv } from "./SettingsEnv";
import styles from "./SettingsFields.module.css";

interface SettingsFieldsProps {
  controller: SessionSettingsController;
  catalog: BackendCatalog;
  session: SessionRecord;
  assistant?: AssistantSettingsSource;
}

// A knob the session has no value for offers Default, so a pick can be taken back.
const withUnset = (options: ChoiceOption[], saved: string | null | undefined): ChoiceOption[] =>
  saved == null ? [{ value: "", label: "Default" }, ...options] : options;

export function SettingsFields({ controller, catalog, session, assistant }: SettingsFieldsProps) {
  const c = controller;
  const current = c.session ?? session;
  const isAssistant = Boolean(assistant);
  const busy = c.loading || c.applying;
  const permissionModes = permissionModesFor(current.backend, catalog);
  // A staged replacement is a new thread, with a profile of its own agent.
  const replacement = assistant && c.assistantReplacementStaged ? { profiles: assistant.accountProfilesFor(c.assistantBackend ?? current.backend) } : null;
  const gates = settingsFieldGates(c, { openedTransport: session.transport, permissionModes, isAssistant, replacement });

  // The live record: a switch the agent makes while the form is open shows at once.
  const fallback = modelFallback(session, catalog, c.models);
  const usage = usageSourceChoices(c.usageProviderOptions, c.usageSelection);
  const tuning = gates.showPermission || gates.showModel || gates.showEffort;

  return (
    <div className={styles.fields}>
      {assistant ? <AssistantFields controller={c} catalog={catalog} assistant={assistant} session={current} disabled={busy} /> : null}

      <SettingsSection>
        <TitleField value={c.title} onChange={c.setTitle} disabled={busy} staged={c.changed.title} />
        {c.transportSwitchAvailable ? (
          <ChoiceRow
            label="Interface"
            value={c.transport ?? current.transport}
            options={c.transportOptions.map((option) => ({ value: option.id, label: transportLabel(option.id, catalog) ?? option.id }))}
            onChange={c.setTransport}
            disabled={busy}
            staged={c.changed.transport}
          />
        ) : null}
        {gates.showAccountProfile ? (
          <ChoiceRow
            label="Account"
            value={c.accountProfileId ?? ""}
            options={[{ value: "", label: "No profile" }, ...gates.accountProfiles.map((profile) => ({ value: profile.id, label: profile.label }))]}
            onChange={(value) => c.setAccountProfileId(value || null)}
            disabled={busy}
            staged={c.changed.profile}
          />
        ) : null}
      </SettingsSection>

      {tuning ? (
        <SettingsSection title="Tuning">
          {gates.showPermission ? (
            <ChoiceRow
              label="Permission mode"
              value={c.permissionMode ?? ""}
              options={withUnset(
                permissionModes.map((mode) => ({ value: mode.id, label: mode.label })),
                current.permission_mode,
              )}
              onChange={(value) => c.setPermissionMode(value || null)}
              disabled={busy}
              staged={c.changed.permission}
            />
          ) : null}
          {gates.showModel ? (
            <div>
              <ChoiceRow
                label="Model"
                value={c.model ?? ""}
                options={[
                  { value: "", label: defaultModelChoiceLabel(c.defaultModelLabel) },
                  ...modelChoices(c.models, c.model, current.model ?? null).map((model) => ({ value: model.id, label: model.label, detail: model.description ?? undefined })),
                ]}
                onChange={(value) => c.setModel(value || null)}
                disabled={busy}
                staged={c.changed.model}
              />
              {fallback ? (
                <RunningModel
                  label={fallback.runningLabel}
                  disabled={busy || (c.changed.model && c.model === fallback.chosen)}
                  onSwitchBack={() => c.setModel(fallback.chosen)}
                  className={styles.running}
                />
              ) : null}
            </div>
          ) : null}
          {gates.showEffort ? (
            <ChoiceRow
              label="Effort"
              value={c.effort ?? ""}
              options={withUnset(
                effortChoices(gates.effortOptions, c.effort ?? "").map((level) => ({ value: level, label: effortLabel(level) })),
                current.effort,
              )}
              onChange={(value) => c.setEffort(value || null)}
              disabled={busy}
              staged={c.changed.effort}
            />
          ) : null}
        </SettingsSection>
      ) : null}

      {gates.advancedVisible ? (
        <section className={styles.advanced}>
          <Disclosure title="Advanced" summary={c.changed.usage || c.changed.args || c.changed.config || c.changed.env ? "Changed" : ""}>
            <SettingsSection>
              {gates.usageSourceVisible ? (
                <>
                  <ChoiceRow
                    label="Usage limits from"
                    value={usage.value}
                    options={usage.choices}
                    onChange={(choice) => {
                      const next = selectUsageSource(c.usageProviderOptions, choice);
                      if (next) c.setUsageSelection(next);
                    }}
                    disabled={busy}
                    staged={c.changed.usage}
                  />
                  {usage.accounts.length > 0 ? (
                    <ChoiceRow
                      label="Usage account"
                      value={c.usageSelection.accountKey ?? ""}
                      options={usage.accounts.map((account) => ({ value: account.account_key, label: account.account_label }))}
                      onChange={(accountKey) => c.setUsageSelection({ ...c.usageSelection, accountKey })}
                      disabled={busy}
                    />
                  ) : null}
                </>
              ) : null}
              {!gates.launchFieldsShown ? null : c.launchFieldsDisabledReason ? (
                <p className={styles.note}>{c.launchFieldsDisabledReason}</p>
              ) : (
                <>
                  {c.launchSettings?.supports_custom_args ? (
                    <LinesField label="CLI arguments" format={ARGS_FORMAT} value={c.argsText} onChange={c.setArgsText} disabled={busy} staged={c.changed.args} />
                  ) : null}
                  {c.launchSettings?.supports_config_overrides ? (
                    <LinesField label="Config overrides" format={CONFIG_FORMAT} value={c.configOverridesText} onChange={c.setConfigOverridesText} disabled={busy} staged={c.changed.config} />
                  ) : null}
                  <SettingsEnv controller={c} disabled={busy} />
                </>
              )}
            </SettingsSection>
          </Disclosure>
        </section>
      ) : null}
    </div>
  );
}
