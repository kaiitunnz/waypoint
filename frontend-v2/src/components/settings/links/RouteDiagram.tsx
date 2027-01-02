"use client";

import type { ReactNode, Ref } from "react";

import { LINK_WAYS, type LinkWayName } from "@waypoint/web-core/links";
import type { LinkGrants } from "@waypoint/web-core/types";

import { Icon } from "@/components/ui/Icon";
import { StatusLamp } from "@/components/ui/StatusLamp";
import { Toggle } from "@/components/ui/Toggle";
import { VisuallyHidden } from "@/components/ui/VisuallyHidden";
import { cx } from "@/lib/cx";

import styles from "./RouteDiagram.module.css";

// A switch of a lane: the way itself, or one thing it allows.
export type LaneSwitch = "access" | keyof LinkGrants;

// What a wire says while its way is being checked or changed.
export type WireState = "waiting" | "checking" | "reached" | "applying" | "failed";

export interface Lane extends LinkGrants {
  on: boolean;
  wire: WireState | null;
  // The switches that cannot be pressed, each with the reason where it is not plain.
  disabled: Partial<Record<LaneSwitch, string | boolean>>;
}

const WIRE_WORDS: Record<WireState, string> = {
  waiting: "Waiting",
  checking: "Checking…",
  reached: "Reached",
  applying: "Applying…",
  failed: "Can’t connect",
};

const PHRASES: Record<LaneSwitch, { row: string; allow: string }> = {
  access: { row: "can list and message sessions", allow: "list and message sessions" },
  read: { row: "can read conversations", allow: "read conversations" },
  reopen: { row: "can reopen sessions", allow: "reopen sessions" },
};

const SWITCHES: LaneSwitch[] = ["access", "read", "reopen"];

interface RouteDiagramProps {
  // This server's name, on the left.
  from: string;
  to: string;
  // The other end as a picker; its name where absent.
  picker?: ReactNode;
  // Null draws one broken wire, for a link with no way left.
  lanes: Record<LinkWayName, Lane> | null;
  onToggle?: (way: LinkWayName, key: LaneSwitch, next: boolean) => void;
}

// Two servers with a wire for each way between them, and under a wire what that way allows.
export function RouteDiagram({ from, to, picker, lanes, onToggle }: RouteDiagramProps) {
  const ends: Record<LinkWayName, [string, string]> = { outgoing: [from, to], incoming: [to, from] };
  const progress = lanes
    ? LINK_WAYS.flatMap((way) => {
        const wire = lanes[way].wire;
        const [caller, reached] = ends[way];
        return wire ? [`${caller} to ${reached}: ${WIRE_WORDS[wire].replace("…", "")}.`] : [];
      }).join(" ")
    : "";
  return (
    <div className={styles.diagram} role="group" aria-label={`Link between ${from} and ${to}`}>
      <div className={styles.endpoints}>
        <div className={styles.endpoint}>
          <span className={styles.caption}>This server</span>
          <ServerName name={from} />
        </div>
        <div className={cx(styles.endpoint, styles.far)}>
          <span className={styles.caption}>{picker ? "Link with" : "Other server"}</span>
          {picker ?? <ServerName name={to} far />}
        </div>
      </div>
      <div className={styles.lanes}>
        {lanes ? (
          LINK_WAYS.map((way) => {
            const lane = lanes[way];
            const [caller, reached] = ends[way];
            const broken = lane.wire === "failed";
            return (
              <section
                key={way}
                aria-label={`${caller} to ${reached}`}
                className={cx(
                  styles.lane,
                  way === "outgoing" ? styles.out : styles.in,
                  // A way being switched on stays drawn as off until it is there.
                  broken ? styles.failed : !lane.on && styles.off,
                  lane.wire === "checking" && styles.checking,
                  lane.wire === "reached" && styles.reached,
                )}
              >
                <Wire state={lane.wire} />
                {SWITCHES.map((key) => {
                  const checked = key === "access" ? lane.on : lane.on && lane[key];
                  const disabled = lane.disabled[key];
                  const why = typeof disabled === "string" ? `. ${disabled}` : "";
                  return (
                    <div key={key} className={cx(styles.row, key !== "access" && styles.grant, !lane.on && styles.idle)}>
                      <span className={styles.words}>
                        <strong>{caller}</strong> {PHRASES[key].row} <span className={styles.server}>@ {reached}</span>
                      </span>
                      <span className={styles.control}>
                        <Toggle
                          label={`Allow ${caller} to ${PHRASES[key].allow} on ${reached}${why}`}
                          checked={checked}
                          disabled={Boolean(disabled)}
                          onChange={(next) => onToggle?.(way, key, next)}
                        />
                      </span>
                    </div>
                  );
                })}
              </section>
            );
          })
        ) : (
          <div className={cx(styles.lane, styles.ended)}>
            <Wire state={null} />
          </div>
        )}
      </div>
      <span aria-live="polite">
        <VisuallyHidden>{progress}</VisuallyHidden>
      </span>
    </div>
  );
}

interface EndpointPickerProps {
  // The server picked; null where none is yet.
  name: string | null;
  open: boolean;
  // While the link is being made, the server is fixed.
  fixed: boolean;
  onPress: () => void;
  ref?: Ref<HTMLButtonElement>;
}

// The far end as a button that picks the server to link with.
export function EndpointPicker({ name, open, fixed, onPress, ref }: EndpointPickerProps) {
  return (
    <button
      ref={ref}
      type="button"
      className={styles.picker}
      aria-label={name ? `Server to link, ${name}` : "Server to link"}
      aria-haspopup="menu"
      aria-expanded={open}
      data-autofocus=""
      disabled={fixed}
      onClick={onPress}
    >
      <span className={styles.glyph}>
        <Icon name="server" size={17} />
      </span>
      <strong className={styles.serverTitle}>{name ?? "Choose"}</strong>
      <span className={styles.caret}>
        <Icon name="chevron-down" size={16} />
      </span>
    </button>
  );
}

function ServerName({ name, far }: { name: string; far?: boolean }) {
  return (
    <div className={cx(styles.name, far && styles.farName)}>
      <span className={styles.glyph}>
        <Icon name="server" size={17} />
      </span>
      <strong className={styles.serverTitle}>{name}</strong>
    </div>
  );
}

function Wire({ state }: { state: WireState | null }) {
  return (
    <div className={styles.wireBox}>
      <div className={styles.wire} aria-hidden="true">
        <i />
        <i />
        <b />
      </div>
      {state ? (
        <span className={styles.status}>
          {state === "checking" || state === "applying" ? <StatusLamp state="working" size="sm" /> : null}
          {state === "reached" ? <Icon name="check" size={14} /> : null}
          {WIRE_WORDS[state]}
        </span>
      ) : null}
    </div>
  );
}
