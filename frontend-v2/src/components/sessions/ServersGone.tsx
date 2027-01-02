"use client";

import { useServerWayBack } from "@/components/hosts/useServerWayBack";
import { Button } from "@/components/ui/Button";
import { Icon } from "@/components/ui/Icon";
import type { ListedServer } from "@/lib/listed-servers";

import styles from "./ServersGone.module.css";

// Where the rows of a list would be when it has none and a server it shows is not heard from,
// which `show` says. It stays mounted either way: a form opened from it outlasts the sentence, so
// rows that arrive meanwhile do not take what is being typed.
export function ServersGone({ servers, show }: { servers: readonly ListedServer[]; show: boolean }) {
  const { wayBack, dialogs } = useServerWayBack();
  return (
    <>
      {show ? (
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
        </div>
      ) : null}
      {dialogs}
    </>
  );
}
