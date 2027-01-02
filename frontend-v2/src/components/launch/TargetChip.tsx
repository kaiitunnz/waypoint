"use client";

import { useRef, useState } from "react";

import { serverSuffix, serverTrouble } from "@waypoint/web-core/merged";
import type { LaunchTargetSummary } from "@waypoint/web-core/types";

import { SshConnectDialog } from "@/components/hosts/SshConnectDialog";
import { AtServer } from "@/components/shell/AtServer";
import { ShowsServer } from "@/components/shell/ShowsServer";
import { MENU_MAX } from "@/components/ui/Choice";
import { Flyout } from "@/components/ui/Flyout";
import { Icon } from "@/components/ui/Icon";
import { StatusLamp, type LampState } from "@/components/ui/StatusLamp";
import { cx } from "@/lib/cx";
import { useSavedServers } from "@/lib/listed-servers";
import { useShellData } from "@/lib/shell-data";
import { sshLamp } from "@/lib/ssh";

import styles from "./TargetChip.module.css";

const needsPassword = (target: LaunchTargetSummary | null) => target?.auth === "password" && !target.connected;

function lampFor(target: LaunchTargetSummary | null): { state: LampState; label: string } {
  if (!target) return { state: "online", label: "This server" };
  if (needsPassword(target)) return { state: "error", label: "SSH password required" };
  return { state: sshLamp(target), label: "SSH target" };
}

interface TargetChipProps {
  // The target the form launches on, and how a choice reaches it.
  activeId: string;
  onSelect: (targetId: string) => void;
  disabled?: boolean;
  // Moves the form to another server; without it the form keeps to its own.
  onPickServer?: (server: string) => void;
}

interface Row {
  key: string;
  name: string;
  state: LampState;
  detail: string | null;
  selected: boolean;
  disabled?: boolean;
  // What a press takes: this server's target, or another server.
  pick: { target: LaunchTargetSummary | null } | { server: string };
}

// "on <target> ▾": where the session launches, a server, or an SSH target of it. A
// password-auth target is connected from here.
export function TargetChip({ activeId, onSelect, disabled, onPickServer }: TargetChipProps) {
  const { key: server, saved, launchTargets } = useShellData();
  const servers = useSavedServers();
  const many = onPickServer !== undefined && servers.length > 1;
  const [open, setOpen] = useState(false);
  const [connecting, setConnecting] = useState<string | null>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const active = launchTargets.targets.find((target) => target.id === activeId) ?? null;
  const lamp = lampFor(active);
  const connectingTarget = launchTargets.targets.find((target) => target.id === connecting) ?? null;

  const choose = (target: LaunchTargetSummary | null) => {
    trigger.current?.focus({ preventScroll: true });
    onSelect(target?.id ?? "");
    setOpen(false);
    if (target && needsPassword(target)) setConnecting(target.id);
  };

  const targetRow = (target: LaunchTargetSummary | null, name: string): Row => {
    const { state, label } = lampFor(target);
    const key = target?.id ?? "";
    return { key: key || "host", name, state, detail: label, selected: key === activeId, pick: { target } };
  };
  // A server that is not there cannot be launched on, and says why.
  const serverRows: Row[] = servers.map((other) => {
    const trouble = serverTrouble(other.standing, other.saved.name);
    const own = other.saved.key === server;
    return {
      key: other.saved.key,
      name: other.saved.name,
      state: trouble ? "offline" : "online",
      detail: trouble?.word ?? null,
      selected: own && activeId === "",
      disabled: trouble !== null && !own,
      pick: own ? { target: null } : { server: other.saved.key },
    };
  });
  const targetRows = launchTargets.targets.map((target) => targetRow(target, target.name));
  const groups: { title: string | null; rows: Row[] }[] = many
    ? [
        { title: "Server", rows: serverRows },
        { title: `SSH targets on ${saved.name}`, rows: targetRows },
      ]
    : [{ title: null, rows: [targetRow(null, saved.name), ...targetRows] }];
  const count = groups.reduce((sum, group) => sum + group.rows.length, 0);
  const press = ({ pick }: Row) => {
    if ("target" in pick) choose(pick.target);
    else {
      setOpen(false);
      onPickServer?.(pick.server);
    }
  };

  return (
    <>
      <span className={styles.on}>
        on
        <button
          ref={trigger}
          type="button"
          className={styles.chip}
          aria-haspopup="dialog"
          aria-expanded={open}
          aria-label={`Launch on ${active ? (many ? `${active.name}${serverSuffix(saved.name, true)}` : active.name) : saved.name}, ${lamp.label}. Change`}
          disabled={disabled}
          onClick={() => setOpen((value) => !value)}
        >
          <StatusLamp state={lamp.state} size="sm" />
          <span className={styles.name}>
            {/* An SSH target's name does not say which server reaches it. */}
            <ShowsServer shows={many && active !== null}>
              <AtServer text={active?.name ?? saved.name} />
            </ShowsServer>
          </span>
          <Icon name="chevron-down" size={15} strokeWidth={2} />
        </button>
      </span>
      <Flyout open={open} onClose={() => setOpen(false)} triggerRef={trigger} title="Launch on" width={300} flush menu={count <= MENU_MAX ? count : undefined}>
        {groups.map((group) =>
          group.rows.length === 0 ? null : (
            <section key={group.title ?? ""}>
              {group.title === null ? null : <h3 className={styles.group}>{group.title}</h3>}
              <ul className={styles.list} role="listbox" aria-label={group.title ?? "Launch on"}>
                {group.rows.map((row) => (
                  <li key={row.key} role="none">
                    <button
                      type="button"
                      role="option"
                      aria-selected={row.selected}
                      disabled={row.disabled}
                      className={cx(styles.row, row.detail === null && styles.single, row.selected && styles.selected)}
                      onClick={() => press(row)}
                    >
                      <span className={styles.lamp}>
                        <StatusLamp state={row.state} size="sm" />
                      </span>
                      <span className={styles.text}>
                        <span className={styles.rowName}>{row.name}</span>
                        {row.detail === null ? null : <span className={styles.detail}>{row.detail}</span>}
                      </span>
                      {row.selected ? <Icon name="check" size={18} /> : null}
                    </button>
                  </li>
                ))}
              </ul>
            </section>
          ),
        )}
      </Flyout>
      {connectingTarget ? (
        <SshConnectDialog
          targetName={connectingTarget.name}
          onConnect={(password) => launchTargets.connect(connectingTarget.id, password)}
          onClose={() => setConnecting(null)}
        />
      ) : null}
    </>
  );
}
