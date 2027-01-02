"use client";

import { useRef, useState } from "react";

import { serversButton } from "@waypoint/web-core/merged";
import type { SavedServer } from "@waypoint/web-core/servers";

import { ServerScope } from "@/components/shell/ServerScope";
import { Flyout } from "@/components/ui/Flyout";
import { Icon } from "@/components/ui/Icon";
import { StatusLamp, type LampState } from "@/components/ui/StatusLamp";
import { usePhoneLayout } from "@/lib/layout";
import { useListedServers, useSavedServers } from "@/lib/listed-servers";
import { useDefaultServer } from "@/lib/server-connections";
import { useShellData } from "@/lib/shell-data";
import { sshLamp } from "@/lib/ssh";

import { AddServerDialog } from "./AddServerDialog";
import { EditServerDialog } from "./EditServerDialog";
import { ServerDownDialog } from "./ServerDownDialog";
import { SshConnectDialog } from "./SshConnectDialog";
import styles from "./HostSwitcher.module.css";
import { SwitcherPanel, type SwitcherAsk } from "./SwitcherPanel";

interface HostSwitcherProps {
  // Over a list of several servers: the button says which the list shows, and its panel picks them.
  lists?: boolean;
  // On a page of one server: the button is about the server alone, not an SSH target of it.
  page?: boolean;
  // The server the button stands for where that is not the one in scope: one with no sign-in, of
  // which nothing was read.
  of?: SavedServer;
  // Runs once the tab has switched to another server.
  onSwitched?: (server: SavedServer) => void;
}

// The server button. Where it is not over a list of several servers, it says the server on screen
// and opens the one to switch to.
export function HostSwitcher({ lists = false, ...props }: HostSwitcherProps) {
  const saved = useSavedServers();
  const listed = useListedServers();
  const fallback = useDefaultServer();
  const several = lists && saved.length > 1;
  // The panel reads one server: the only one listed, else the one the app stands on.
  const alone = several && listed.length === 1 && listed[0].data ? listed[0].saved : null;
  const scope = (several ? (alone ?? fallback) : null)?.key;
  if (!several || !scope) return <Switcher lists={false} {...props} />;
  return (
    <ServerScope server={scope} fallback={null}>
      <Switcher lists {...props} />
    </ServerScope>
  );
}

function Switcher({ lists = false, page = false, of, onSwitched }: HostSwitcherProps) {
  const shell = useShellData();
  const phone = usePhoneLayout();
  const { connection, launchTargets } = shell;
  const saved = useSavedServers();
  const listed = useListedServers();
  const [open, setOpen] = useState(false);
  // A dialog over the open popover or sheet, which stays put underneath it and does not dismiss.
  const [ask, setAsk] = useState<SwitcherAsk | null>(null);
  const trigger = useRef<HTMLButtonElement>(null);

  const title = lists ? "Servers" : "Switch server";
  const activeTarget = page ? null : (launchTargets.targets.find((target) => target.id === launchTargets.activeTargetId) ?? null);
  const sshBlocked = activeTarget?.auth === "password" && !activeTarget.connected;
  const lamp: { state: LampState; label: string } = sshBlocked
    ? { state: "error", label: "SSH disconnected" }
    : of || shell.standing === "signed-out"
      ? { state: "unknown", label: "Signed out" }
      : connection === "open"
      ? // The lamp stands beside a chosen SSH target's name, so it answers for the target.
        { state: activeTarget ? sshLamp(activeTarget) : "online", label: "Live" }
      : { state: "working", label: "Connecting" };
  const button = lists
    ? serversButton(
        listed.map((server) => ({ name: server.saved.name, standing: server.standing })),
        saved.length,
      )
    : null;
  // A button that stands for one server, and it is there, carries its lamp and SSH target.
  const lit = !button || button.lamp;
  const label = button && phone && button.unavailable > 0 ? button.short : button?.label;
  const name = lit ? (activeTarget?.name ?? label ?? (of ?? shell.saved).name) : (label ?? "");
  const spoken = button ? `${button.spoken}. ${title}` : `${name}, ${lamp.label}. ${title}`;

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
        aria-label={spoken}
        onClick={() => setOpen((value) => !value)}
      >
        {lit ? <StatusLamp state={lamp.state} size="sm" /> : null}
        <span className={styles.name}>{name}</span>
        {button && button.unavailable > 0 ? (
          <span className={styles.sign}>
            <Icon name="alert" size={14} strokeWidth={2} />
            {button.counted ? button.unavailable : null}
          </span>
        ) : null}
        <Icon name="chevron-down" size={15} strokeWidth={2} />
      </button>
      <Flyout open={open} onClose={() => requestOpen(false)} triggerRef={trigger} title={title} width={380} flush>
        <SwitcherPanel onDone={done} onAsk={setAsk} lists={lists} page={page} of={of} onSwitched={onSwitched} />
      </Flyout>
      {ask && askedTarget ? (
        <SshConnectDialog
          targetName={askedTarget.name}
          onConnect={(password) => launchTargets.connect(askedTarget.id, password)}
          onConnected={() => {
            launchTargets.selectTarget(askedTarget.id);
            done();
          }}
          onClose={() => setAsk(null)}
        />
      ) : null}
      {ask?.kind === "sign-in" ? (
        <AddServerDialog start={ask.start} onClose={() => setAsk(null)} onConnected={done} />
      ) : null}
      {ask?.kind === "edit" ? <EditServerDialog server={ask.server} onClose={() => setAsk(null)} /> : null}
      {ask?.kind === "down" ? <ServerDownDialog {...ask.down} onClose={() => setAsk(null)} /> : null}
    </>
  );
}
