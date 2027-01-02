"use client";

import { useCallback, useEffect, useMemo, useRef, useState, type Ref } from "react";

import { useLinks } from "@waypoint/web-core/hooks/useLinks";
import { useServerNow } from "@waypoint/web-core/hooks/useServerNow";
import { linkRow, type LinkRow } from "@waypoint/web-core/links";
import type { LinkView } from "@waypoint/web-core/types";

import { ActionChip } from "@/components/ui/ActionChip";
import { Button } from "@/components/ui/Button";
import { Icon, type IconName } from "@/components/ui/Icon";
import { LoadFailed } from "@/components/ui/LoadFailed";
import { StatusLamp } from "@/components/ui/StatusLamp";
import { cx } from "@/lib/cx";
import { usePhoneLayout } from "@/lib/layout";

import screen from "../SettingsScreen.module.css";
import { LinkDialog } from "./LinkDialog";
import styles from "./LinkedServers.module.css";
import { MakeLinkDialog } from "./MakeLinkDialog";
import { useLinkSurroundings } from "./useLinkSurroundings";

const GLYPHS: Record<LinkRow["icon"], IconName> = {
  both: "arrows-both",
  out: "arrow-right",
  in: "arrow-right",
  broken: "arrow-broken",
};

export function LinkedServers() {
  const surroundings = useLinkSurroundings();
  const { links, failed, reload } = useLinks(surroundings.host, surroundings.token);
  const phone = usePhoneLayout();
  const now = useServerNow();
  // The other server's id while one link is shown.
  const [shown, setShown] = useState<string | null>(null);
  // Set while a link is being made, to a saved server's key where one is picked already.
  const [making, setMaking] = useState<{ server: string | null; start: boolean } | null>(null);
  const rows = useRef(new Map<string, HTMLButtonElement>());
  const add = useRef<HTMLButtonElement>(null);
  // Where the focus goes once a removed link has left the list.
  const focusNext = useRef<{ after: string; index: number } | null>(null);

  const list = useMemo(() => links?.links ?? [], [links]);
  const open = list.find((link) => link.server_id === shown) ?? null;

  useEffect(() => {
    const wanted = focusNext.current;
    if (!wanted || list.some((link) => link.server_id === wanted.after)) return;
    focusNext.current = null;
    const next = list[Math.min(wanted.index, list.length - 1)];
    (next ? rows.current.get(next.server_id) : add.current)?.focus({ preventScroll: true });
  }, [list]);

  const removed = useCallback(
    (serverId: string) => {
      setShown(null);
      focusNext.current = { after: serverId, index: list.findIndex((link) => link.server_id === serverId) };
    },
    [list],
  );
  const register = useCallback((serverId: string, node: HTMLButtonElement | null) => {
    if (node) rows.current.set(serverId, node);
    else rows.current.delete(serverId);
  }, []);

  const start = () => setMaking({ server: null, start: false });
  return (
    <div className={styles.section}>
      <div className={cx(styles.head, !list.length && styles.bare)}>
        {phone ? <span className={styles.scope}>This server</span> : <h2 className={cx(screen.title, styles.title)}>Linked servers</h2>}
        {list.length ? (
          <ActionChip ref={add} icon="plus" onClick={start}>
            Link a server
          </ActionChip>
        ) : null}
      </div>
      {failed && links === undefined ? (
        <LoadFailed title="Couldn’t load the linked servers" onRetry={() => void reload()} line />
      ) : links === null ? (
        <p className={styles.old}>Update Waypoint on this server to link it with another.</p>
      ) : links && !list.length ? (
        <EmptyLinks addRef={add} onAdd={start} />
      ) : links ? (
        <LinkList server={links.server.name} links={list} now={now} register={register} onOpen={setShown} />
      ) : null}
      {links && open ? (
        <LinkDialog
          key={open.server_id}
          link={open}
          here={links.server}
          surroundings={surroundings}
          reload={reload}
          onClose={() => setShown(null)}
          onRemoved={() => removed(open.server_id)}
          onLink={(server, starting) => {
            setShown(null);
            setMaking({ server, start: starting });
          }}
        />
      ) : null}
      {links && making ? (
        <MakeLinkDialog
          here={links.server}
          links={list}
          surroundings={surroundings}
          initial={making}
          reload={reload}
          onClose={() => setMaking(null)}
        />
      ) : null}
    </div>
  );
}

function EmptyLinks({ addRef, onAdd }: { addRef: Ref<HTMLButtonElement>; onAdd: () => void }) {
  return (
    <div className={styles.empty}>
      <div className={styles.figure} aria-hidden="true">
        <span>
          <Icon name="server" size={18} />
        </span>
        <i />
        <span>
          <Icon name="server" size={18} />
        </span>
      </div>
      <div>
        <h3>No linked servers</h3>
        <p>Agents on linked servers can see each other’s sessions, message them and read their conversations.</p>
        <Button ref={addRef} variant="primary" size="sm" className={styles.first} onClick={onAdd}>
          <Icon name="plus" size={16} />
          Link a server
        </Button>
      </div>
    </div>
  );
}

interface LinkListProps {
  server: string;
  links: LinkView[];
  now: number;
  // Told of each row's button, by the other server's id, for the focus to return to.
  register: (serverId: string, node: HTMLButtonElement | null) => void;
  onOpen: (serverId: string) => void;
}

// This server with a branch for each server it is linked with.
function LinkList({ server, links, now, register, onOpen }: LinkListProps) {
  return (
    <div className={styles.list}>
      <div className={styles.root}>
        <span>
          <Icon name="server" size={17} />
        </span>
        <strong>{server}</strong>
      </div>
      <ul className={styles.branches}>
        {links.map((link) => {
          const row = linkRow(link, now);
          return (
            <li key={link.server_id}>
              <button
                type="button"
                ref={(node) => register(link.server_id, node)}
                className={styles.branch}
                onClick={() => onOpen(link.server_id)}
              >
                <span className={cx(styles.path, row.icon === "in" && styles.inward)}>
                  <Icon name={GLYPHS[row.icon]} size={22} />
                </span>
                <span className={styles.label}>
                  <strong>{link.name}</strong>
                  <span className={cx(styles.meta, row.needsYou && styles.needsYou)}>
                    {row.needsYou ? <StatusLamp state="needs" size="sm" flat /> : null}
                    <span>{row.text}</span>
                  </span>
                </span>
                {row.time ? (
                  <span className={styles.time} aria-label={row.time === "Never used" ? row.time : `Last used ${row.time}`}>
                    {row.time}
                  </span>
                ) : (
                  <span className={cx(styles.time, styles.untimed)} aria-hidden="true" />
                )}
                <span className={styles.chev} aria-hidden="true">
                  <Icon name="chevron-right" size={16} />
                </span>
              </button>
            </li>
          );
        })}
      </ul>
    </div>
  );
}
