"use client";

import { useRef, useState } from "react";

import { describeHost } from "@waypoint/web-core/hostPicker";
import { readRecentHosts } from "@waypoint/web-core/recentHosts";

import { Flyout } from "@/components/ui/Flyout";
import { Icon } from "@/components/ui/Icon";
import { StatusLamp, type LampState } from "@/components/ui/StatusLamp";
import { signOutServer, useAuth } from "@/lib/auth";
import { useShellData } from "@/lib/shell-data";
import { sshLamp } from "@/lib/ssh";

import { AddServerDialog } from "./AddServerDialog";
import { ServerDownDialog } from "./ServerDownDialog";
import { SshConnectDialog } from "./SshConnectDialog";
import styles from "./HostSwitcher.module.css";
import { SwitcherPanel, type SwitcherAsk } from "./SwitcherPanel";

const LABEL = "Switch server";

export function HostSwitcher() {
  const { host, connection, launchTargets } = useShellData();
  const { current } = useAuth();
  const [open, setOpen] = useState(false);
  const [recents, setRecents] = useState(readRecentHosts);
  // A dialog over the open popover or sheet, which stays put underneath it and does not dismiss.
  const [ask, setAsk] = useState<SwitcherAsk | null>(null);
  const trigger = useRef<HTMLButtonElement>(null);

  const activeTarget = launchTargets.targets.find((target) => target.id === launchTargets.activeTargetId) ?? null;
  const sshBlocked = activeTarget?.auth === "password" && !activeTarget.connected;
  const lamp: { state: LampState; label: string } = sshBlocked
    ? { state: "error", label: "SSH disconnected" }
    : connection === "open"
      ? // The lamp stands beside a chosen SSH target's name, so it answers for the target.
        { state: activeTarget ? sshLamp(activeTarget) : "online", label: "Live" }
      : { state: "working", label: "Connecting" };
  const name = activeTarget?.name ?? current?.name ?? describeHost(host, { recents });

  const done = () => {
    setAsk(null);
    setOpen(false);
    trigger.current?.focus();
  };
  const requestOpen = (next: boolean) => {
    if (!next && ask) return;
    setOpen(next);
  };
  const askedTarget = ask?.kind === "ssh" ? (launchTargets.targets.find((target) => target.id === ask.targetId) ?? null) : null;

  return (
    <>
      <button
        ref={trigger}
        type="button"
        className={styles.chip}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-label={`${name}, ${lamp.label}. ${LABEL}`}
        onClick={() => {
          if (!open) setRecents(readRecentHosts());
          setOpen((value) => !value);
        }}
      >
        <StatusLamp state={lamp.state} size="sm" />
        <span className={styles.name}>{name}</span>
        <Icon name="chevron-down" size={15} strokeWidth={2} />
      </button>
      <Flyout open={open} onClose={() => requestOpen(false)} triggerRef={trigger} title={LABEL} width={380} flush>
        <SwitcherPanel recents={recents} onDone={done} onAsk={setAsk} />
      </Flyout>
      {ask && askedTarget ? (
        <SshConnectDialog
          targetName={askedTarget.name}
          onConnect={async (password) => {
            const outcome = await launchTargets.connect(askedTarget.id, password);
            if (outcome.connected) {
              launchTargets.selectTarget(askedTarget.id);
              done();
            }
            return outcome;
          }}
          onClose={() => setAsk(null)}
        />
      ) : null}
      {ask?.kind === "sign-in" ? (
        <AddServerDialog
          start={ask.start}
          onClose={() => setAsk(null)}
          onConnected={done}
          onSignOut={(serverKey) => {
            signOutServer(serverKey);
            setAsk(null);
          }}
        />
      ) : null}
      {ask?.kind === "down" ? (
        <ServerDownDialog name={ask.name} needsHttps={ask.needsHttps} onRetry={ask.retry} onClose={() => setAsk(null)} />
      ) : null}
    </>
  );
}
