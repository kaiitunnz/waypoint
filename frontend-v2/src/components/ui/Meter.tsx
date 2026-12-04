import type { UsageTone } from "@waypoint/web-core/usage";

import { cx } from "@/lib/cx";

import styles from "./Meter.module.css";

export type MeterTone = "working" | "calm" | "warn" | "danger";

// Limit pressure keeps its tone; a healthy bar takes the caller's calm one.
export function meterTone(tone: UsageTone, calm: MeterTone): MeterTone {
  return tone === "good" ? calm : tone;
}

// A tick on the bar: ahead of the fill, reached by it, or muted.
export interface MeterMark {
  // 0 to 100.
  at: number;
  state: "ahead" | "crossed" | "quiet";
  // Shown as a tooltip on a pointer client.
  label?: string;
}

interface MeterProps {
  // 0 to 100, or null when unknown.
  value: number | null;
  tone?: MeterTone;
  label: string;
  className?: string;
  // Ticks on the bar, for a level the fill is measured against.
  marks?: MeterMark[];
}

// A thin bar for task progress and limit pressure. Limit pressure uses warn and
// danger, never brass.
export function Meter({ value, tone = "working", label, className, marks }: MeterProps) {
  // The empty track alone: a progressbar would announce zero.
  const track =
    value === null ? (
      <span aria-hidden="true" className={cx(styles.meter, !marks?.length && className)} />
    ) : (
      <Fill value={value} tone={tone} label={label} className={marks?.length ? undefined : className} />
    );
  if (!marks?.length) return track;
  // The track clips its fill, so the ticks sit beside it in a box that does not.
  return (
    <span className={cx(styles.box, className)}>
      {track}
      {value === null
        ? null
        : marks.map((mark) => (
            <i
              key={mark.at}
              aria-hidden="true"
              title={mark.label}
              className={cx(styles.mark, styles[mark.state])}
              style={{ left: `${Math.min(100, Math.max(0, mark.at))}%` }}
            />
          ))}
    </span>
  );
}

function Fill({ value, tone, label, className }: { value: number; tone: MeterTone; label: string; className?: string }) {
  const percent = Math.min(100, Math.max(0, Math.round(value)));
  return (
    <span
      role="progressbar"
      aria-label={label}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={percent}
      className={cx(styles.meter, styles[tone], className)}
    >
      <i style={{ width: `${percent}%` }} />
    </span>
  );
}
