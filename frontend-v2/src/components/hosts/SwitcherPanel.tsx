"use client";

import { useMemo, useState } from "react";

import { sameOrigin } from "@waypoint/web-core/backendAddress";
import { useRecentHosts } from "@waypoint/web-core/hooks/useRecentHosts";
import { useServerChecks } from "@waypoint/web-core/hooks/useServerChecks";
import { useTailnetSnapshot } from "@waypoint/web-core/hooks/useTailnetSnapshot";
import {
  buildHostGroups,
  buildSshRows,
  isPageDeviceBackend,
  pageDevice,
  rowKeyFor,
  type HostRow,
  type ServerRowState,
} from "@waypoint/web-core/hostPicker";
import type { SavedServer } from "@waypoint/web-core/servers";
import { SETTINGS_HREF } from "@waypoint/web-core/shellNav";

import { ThemeRow } from "@/components/settings/DeviceSections";
import { Icon } from "@/components/ui/Icon";
import { MenuButton } from "@/components/ui/MenuButton";
import { LinkRow, SettingsSection } from "@/components/ui/Settings";
import { useToast } from "@/components/ui/Toast";
import { savedServer, switchServer, useAuth } from "@/lib/auth";
import { usePointerUI } from "@/lib/layout";
import { useListedServers, useSavedServers } from "@/lib/listed-servers";
import { useShellData } from "@/lib/shell-data";
import { sshLamp } from "@/lib/ssh";

import type { SignInStart } from "./AddServerDialog";
import { HostPicker } from "./HostPicker";
import { ListedRows } from "./ListedRows";
import type { PickerRowEnd } from "./PickerRow";
import { serverDown, type ServerDown } from "./ServerDownDialog";
import { ServerRows } from "./ServerRows";
import { useServerWayBack } from "./useServerWayBack";
import styles from "./SwitcherPanel.module.css";

// What the switcher asks for in a dialog, which stands over it.
export type SwitcherAsk =
  | { kind: "ssh"; targetId: string }
  | { kind: "sign-in"; start: SignInStart }
  | { kind: "edit"; server: SavedServer }
  | { kind: "down"; down: ServerDown };

interface SwitcherPanelProps {
  onDone: () => void;
  onAsk: (ask: SwitcherAsk) => void;
  // Over lists of several servers: which they show, in place of which one is on screen.
  lists: boolean;
  // On a page of one server, which SSH targets have no part in.
  page: boolean;
  // The server on screen where that is not the one in scope: one with no sign-in.
  of?: SavedServer;
  onSwitched?: (server: SavedServer) => void;
}

const NO_SERVERS: SavedServer[] = [];

export function SwitcherPanel({ onDone, onAsk, lists, page, of, onSwitched }: SwitcherPanelProps) {
  const { host, token, saved: scoped, launchTargets } = useShellData();
  const saved = of ?? scoped;
  const { servers } = useAuth();
  const kept = useSavedServers();
  const listed = useListedServers();
  const signIn = (server: SavedServer) =>
    onAsk({ kind: "sign-in", start: { url: server.url, name: server.name, serverKey: server.key } });
  const edit = (server: SavedServer) => onAsk({ kind: "edit", server });
  const { wayBack } = useServerWayBack(({ server, action }) => (action === "sign-in" ? signIn : edit)(server.saved));
  const pointer = usePointerUI();
  const { snapshot } = useTailnetSnapshot({ kind: "backend", host, token });
  // Lists over several servers have their connections to say which answer.
  const checks = useServerChecks(lists ? NO_SERVERS : servers);
  // SSH targets are one server's, so they show beside a list of that one alone.
  const targets = lists ? listed.length === 1 : !page;
  const recents = useRecentHosts(servers);
  const [query, setQuery] = useState("");
  const { toast } = useToast();

  const activeId = launchTargets.activeTargetId;
  // The snapshot is the signed-in backend's view: its `is_self` peer is This device
  // only when that backend runs on the machine serving the page.
  const groups = useMemo(() => {
    const device = pageDevice();
    return buildHostGroups({
      ...device,
      snapshot,
      selfIsPageHost: isPageDeviceBackend(host, device.pageHost),
      recents,
      saved: servers,
      query,
    });
  }, [host, snapshot, recents, servers, query]);
  const sshRows = useMemo(
    () =>
      (targets ? buildSshRows(launchTargets.targets, query) : []).map((row) => ({
        ...row,
        online: sshLamp(launchTargets.targets.find((t) => t.id === row.targetId)),
      })),
    [launchTargets.targets, query, targets],
  );

  // Shows the server on screen itself, leaving any SSH target.
  const stay = () => {
    launchTargets.selectTarget("");
    onDone();
  };
  const show = (pressed: SavedServer) => {
    // A retry can have found the sign-in refused since the press.
    const server = savedServer(pressed.key) ?? pressed;
    if (!server.token) {
      signIn(server);
    } else if (!of && server.key === saved.key && sameOrigin(server.url, host)) {
      stay();
    } else {
      // Also the server on screen, once another tab has signed in to it at a new address, and a tab
      // with no sign-in of its own.
      switchServer(server.key);
      onDone();
      onSwitched?.(server);
    }
  };

  const press = (server: SavedServer, action: ServerRowState["press"]) => {
    if (action === "switch") show(server);
    else if (action === "sign-in") signIn(server);
    else onAsk({ kind: "down", down: serverDown(server, checks, { onReached: () => show(server), onEdit: () => edit(server) }) });
  };

  const select = (row: HostRow) => {
    if (row.kind === "ssh" && row.targetId) {
      const target = launchTargets.targets.find((t) => t.id === row.targetId);
      if (target?.auth === "password" && !target.connected) {
        onAsk({ kind: "ssh", targetId: row.targetId });
      } else {
        launchTargets.selectTarget(row.targetId);
        onDone();
      }
    } else if (rowKeyFor(groups, row.url) === rowKeyFor(groups, of?.url ?? host)) {
      // Another address of the server on screen, such as its This device row.
      if (of) signIn(of);
      else stay();
    } else {
      onAsk({ kind: "sign-in", start: { url: row.url, name: row.name } });
    }
  };

  const endFor = (row: HostRow): PickerRowEnd | undefined => {
    const target = row.kind === "ssh" ? launchTargets.targets.find((t) => t.id === row.targetId) : undefined;
    if (!target) return undefined;
    const check = target.id === activeId ? <Icon name="check" size={16} strokeWidth={2.2} /> : null;
    if (target.auth !== "password" || !target.connected) return check ? { mark: check } : undefined;
    return {
      controls: (
        <>
          {check}
          <MenuButton
            label={`${target.name} actions`}
            title={target.name}
            size="sm"
            items={[{ id: "disconnect", label: "Disconnect" }]}
            onSelect={() =>
              void launchTargets.disconnect(target.id).then((failure) => {
                if (failure) toast({ message: failure, tone: "error", key: "disconnect" });
              })
            }
          />
        </>
      ),
    };
  };

  return (
    <div className={styles.panel}>
      <HostPicker
        groups={groups}
        servers={
          lists ? (
            <ListedRows
              rows={groups.saved}
              servers={kept}
              wayBack={wayBack}
              onPressAlone={() => (activeId ? stay() : undefined)}
              onEdit={(server) => edit(server.saved)}
            />
          ) : (
            <ServerRows
              rows={groups.saved}
              servers={servers}
              reach={checks.reach}
              currentKey={saved.key}
              checked={!activeId}
              onPress={press}
              onEdit={edit}
            />
          )
        }
        endFor={endFor}
        extraGroups={[{ id: "ssh", title: "SSH targets", rows: sshRows }]}
        query={query}
        onQueryChange={setQuery}
        selectedKey={activeId ? `ssh:${activeId}` : null}
        onSelect={select}
        onAdd={() => onAsk({ kind: "sign-in", start: { url: "", name: "" } })}
      />
      {/* Touch has no nav rail, so the sheet carries the quick theme choice and the way to settings. */}
      {pointer ? null : (
        <div className={styles.footer}>
          <SettingsSection>
            <ThemeRow />
            <LinkRow label="Settings" href={SETTINGS_HREF} onNavigate={onDone} />
          </SettingsSection>
        </div>
      )}
    </div>
  );
}
