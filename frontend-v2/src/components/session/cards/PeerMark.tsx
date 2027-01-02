"use client";

import { useRef } from "react";

import { peerSenderAddress, peerSenderLabel } from "@waypoint/web-core/links";
import type { PeerSender } from "@waypoint/web-core/types";

import { useReveal } from "@/components/ui/Reveal";

import styles from "./PeerMark.module.css";

// Who sent a message from a linked server, over its text. Hover or a long press shows the
// address an agent writes to.
export function PeerMark({ sender, className = styles.mark }: { sender: PeerSender; className?: string }) {
  const ref = useRef<HTMLSpanElement>(null);
  const reveal = useReveal(ref, peerSenderAddress(sender), { mono: true, always: true, preferAbove: true });
  return (
    <>
      <span ref={ref} className={className} {...reveal.props}>
        {peerSenderLabel(sender)}
      </span>
      {reveal.tip}
    </>
  );
}
