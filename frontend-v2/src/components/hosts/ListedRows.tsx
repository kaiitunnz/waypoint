"use client";

import type { HostRow } from "@waypoint/web-core/hostPicker";

import { ActionChip } from "@/components/ui/ActionChip";
import { Icon } from "@/components/ui/Icon";
import { MenuButton } from "@/components/ui/MenuButton";
import { Cut } from "@/components/ui/Reveal";
import { StatusLamp } from "@/components/ui/StatusLamp";
import { listAllServers, setServerListed, showOnlyServer, signOutServer, useAuth } from "@/lib/auth";
import { cx } from "@/lib/cx";
import type { ListedServer } from "@/lib/listed-servers";

import styles from "./HostPicker.module.css";
import type { WayBack } from "./useServerWayBack";

interface ListedRowsProps {
  // The picker's `saved` group, which says each server's address.
  rows: HostRow[];
  servers: readonly ListedServer[];
  wayBack: (server: ListedServer) => WayBack | null;
  // Pressing the only server listed leaves an SSH target of it.
  onPressAlone: () => void;
  onEdit: (server: ListedServer) => void;
}

const check = <Icon name="check" size={16} strokeWidth={2.2} />;

// The servers a tab's lists can show. A press anywhere on a row shows or leaves out its server.
export function ListedRows({ rows, servers, wayBack, onPressAlone, onEdit }: ListedRowsProps) {
  const { hidden } = useAuth();
  const shown = servers.length - hidden.length;
  return (
    <section aria-label="Servers">
      <ul className={styles.rows}>
        <li className={styles.item}>
          <button type="button" role="checkbox" aria-checked={hidden.length === 0} className={styles.pick} onClick={listAllServers}>
            <span />
            <span className={styles.pickWhat}>
              <span className={styles.pickName}>All servers</span>
            </span>
          </button>
          <span className={styles.tick}>{hidden.length === 0 ? check : null}</span>
          <span className={styles.pickMenu} />
        </li>
        {servers.map((server) => {
          const { key, name } = server.saved;
          const listed = !hidden.includes(key);
          const alone = listed && shown === 1;
          const way = wayBack(server);
          const lamp = way ? "offline" : server.standing === "online" ? "online" : "unknown";
          const address = rows.find((row) => row.serverKey === key)?.address ?? "";
          return (
            <li key={key} className={cx(styles.item, way && styles.offline)}>
              <button
                type="button"
                role="checkbox"
                aria-checked={listed}
                aria-disabled={alone || undefined}
                className={styles.pick}
                onClick={() => (alone ? onPressAlone() : setServerListed(key, !listed))}
              >
                <StatusLamp state={lamp} size="sm" />
                <span className={cx(styles.pickWhat, !way && styles.addressed)}>
                  <span className={styles.pickName}>{name}</span>
                  {way ? (
                    <span className={styles.pickWord}>{way.word}</span>
                  ) : (
                    <Cut className={cx(styles.pickAddress, "mono")} text={address} mono />
                  )}
                </span>
              </button>
              {way ? (
                <ActionChip className={styles.pickWay} disabled={way.busy} onClick={way.run}>
                  {way.label}
                </ActionChip>
              ) : null}
              <span className={styles.tick}>{listed ? check : null}</span>
              <span className={styles.pickMenu}>
                <MenuButton
                  label={`${name} actions`}
                  title={name}
                  size="sm"
                  items={[
                    { id: "only", label: "Show only this" },
                    ...(server.saved.token
                      ? [
                          { id: "edit", label: "Edit" },
                          { id: "sign-out", label: "Sign out" },
                        ]
                      : [{ id: "sign-out", label: "Remove from list" }]),
                  ]}
                  onSelect={(id) => {
                    if (id === "only") showOnlyServer(key);
                    else if (id === "edit") onEdit(server);
                    else signOutServer(key);
                  }}
                />
              </span>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
