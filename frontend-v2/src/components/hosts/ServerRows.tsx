"use client";

import { serverRowState, type HostRow, type ServerReach, type ServerRowState } from "@waypoint/web-core/hostPicker";
import type { SavedServer } from "@waypoint/web-core/servers";

import { Icon } from "@/components/ui/Icon";
import { MenuButton } from "@/components/ui/MenuButton";
import { signOutServer } from "@/lib/auth";

import styles from "./HostPicker.module.css";
import { PickerRow, type PickerRowEnd } from "./PickerRow";

interface ServerRowsProps {
  // The picker's `saved` group, and the entries it was made from.
  rows: HostRow[];
  servers: SavedServer[];
  reach: ReadonlyMap<string, ServerReach>;
  // The entry of the server on screen.
  currentKey: string | null;
  // False while an SSH target of that server is in use, whose row then carries the check.
  checked?: boolean;
  // The address a sign-in form beside the list is for.
  selectedKey?: string | null;
  onPress: (server: SavedServer, press: ServerRowState["press"]) => void;
  onEdit: (server: SavedServer) => void;
  headingLevel?: "h2" | "h3";
}

// The servers this device keeps a sign-in for. A signed-in one is edited and signed out from its
// row's menu.
export function ServerRows({
  rows,
  servers,
  reach,
  currentKey,
  checked = true,
  selectedKey,
  onPress,
  onEdit,
  headingLevel: Heading = "h3",
}: ServerRowsProps) {
  if (rows.length === 0) return null;
  return (
    <section aria-label="Servers">
      <Heading className={styles.head}>
        Servers <span>{rows.length}</span>
      </Heading>
      <ul className={styles.rows}>
        {rows.map((row) => {
          const server = servers.find((entry) => entry.key === row.serverKey);
          if (!server) return null;
          const state = serverRowState(Boolean(server.token), reach.get(server.url), row.online);
          const current = server.key === currentKey;
          const end: PickerRowEnd =
            state.press === "sign-in"
              ? { mark: <span className={styles.chip}>Sign in</span> }
              : {
                  controls: (
                    <>
                      {current && checked ? <Icon name="check" size={16} strokeWidth={2.2} /> : null}
                      <MenuButton
                        label={`${server.name} actions`}
                        title={server.name}
                        size="sm"
                        items={[
                          { id: "edit", label: "Edit" },
                          { id: "sign-out", label: "Sign out" },
                        ]}
                        onSelect={(id) => (id === "edit" ? onEdit(server) : signOutServer(server.key))}
                      />
                    </>
                  ),
                };
          return (
            <PickerRow
              key={server.key}
              {...end}
              lamp={state.lamp}
              name={server.name}
              note={state.note}
              address={row.address}
              selected={current || row.key === selectedKey}
              dim={state.lamp === "offline"}
              onPress={() => onPress(server, state.press)}
            />
          );
        })}
      </ul>
    </section>
  );
}
