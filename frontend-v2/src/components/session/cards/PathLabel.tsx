"use client";

import { useRef, useState, type CSSProperties } from "react";

import { useLongPress } from "@waypoint/web-core/hooks/useLongPress";
import { splitFileName, textColumns } from "@waypoint/web-core/workspacePaths";

import { useReveal } from "@/components/ui/Reveal";
import { cx } from "@/lib/cx";

import { useTranscriptHold } from "../SessionContext";
import styles from "./PathLabel.module.css";

interface PathLabelProps {
  dir: string;
  base: string;
  // The whole path, shown on hover and when a long press opens it.
  full: string;
  className?: string;
  // All of `full`, wrapped, where nothing may be cut.
  whole?: boolean;
  // A folder alone: its end is the part to read, so it takes the text colour.
  folder?: boolean;
}

// One line, unless `whole`: the folder gives way first, from its left, then the middle
// of the name.
export function PathLabel({ whole, ...props }: PathLabelProps) {
  return whole ? <span className={cx(styles.path, styles.open, props.className)}>{props.full}</span> : <CutPath {...props} />;
}

function CutPath({ dir, base, full, className, folder }: Omit<PathLabelProps, "whole">) {
  const [open, setOpen] = useState(false);
  const hold = useTranscriptHold();
  const press = useLongPress((element) => {
    hold(element, open);
    setOpen(!open);
  });
  // A long press opens the path in place, so the reveal is the pointer's only.
  const ref = useRef<HTMLSpanElement>(null);
  const reveal = useReveal(ref, full, { mono: true, touch: false });
  const name = splitFileName(base);
  const columns = { "--name": textColumns(base), "--tail": textColumns(name.tail) } as CSSProperties;
  return (
    <>
      <span ref={ref} className={cx(styles.path, open && styles.open, folder && styles.folder, className)} style={columns}
        {...press}
        {...reveal.props}
        // Both hooks need the press, so neither spread may supply it.
        onPointerDown={(event) => {
          reveal.props.onPointerDown(event);
          press.onPointerDown(event);
        }}
      >
        {open ? (
          full
        ) : (
          <bdi dir="ltr">
            {dir ? (
              <span className={styles.dir}>
                <bdi dir="ltr">{dir}</bdi>
              </span>
            ) : null}
            {name.head ? <span className={styles.head}>{name.head}</span> : null}
            <span className={styles.tail}>{name.tail}</span>
          </bdi>
        )}
      </span>
      {reveal.tip}
    </>
  );
}
