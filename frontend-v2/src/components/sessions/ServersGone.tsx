"use client";

import { useServerWayBack } from "@/components/hosts/useServerWayBack";
import { Button } from "@/components/ui/Button";
import { Icon } from "@/components/ui/Icon";
import type { ListedServer } from "@/lib/listed-servers";

import styles from "./ServersGone.module.css";

// Where a list would be, once every server it shows is not heard from and none has left it a row.
export function ServersGone({ servers }: { servers: readonly ListedServer[] }) {
  const { wayBack, dialogs } = useServerWayBack();
  return (
    <div className={styles.block} role="alert">
      <span className={styles.glyph}>
        <Icon name="alert" size={24} />
      </span>
      {servers.map((server) => {
        const way = wayBack(server);
        return way ? (
          <div key={server.saved.key} className={styles.server}>
            <p className={styles.sentence}>{way.sentence}</p>
            <Button busy={way.busy} onClick={way.run}>
              {way.label}
            </Button>
          </div>
        ) : null;
      })}
      {dialogs}
    </div>
  );
}
